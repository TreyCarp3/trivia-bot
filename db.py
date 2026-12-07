"""Storage and scoring. Standard library only (sqlite3), so it runs and tests anywhere.

Points are never stored as running totals. They are summed from the answers table:
  daily score     = correct answers in one quiz x 10
  quarter tally   = correct answers in quizzes whose quarter is e.g. "2026-Q4" x 10
So the quarterly reset is just a new quarter key; history is kept.
"""
import json
import random
import sqlite3
import threading
from datetime import date, datetime

SCHEMA = """
CREATE TABLE IF NOT EXISTS questions (
    id          INTEGER PRIMARY KEY,
    text        TEXT NOT NULL UNIQUE,
    choices     TEXT NOT NULL,          -- JSON list of 2-4 strings
    answer_idx  INTEGER NOT NULL,
    category    TEXT,
    used_on     TEXT                    -- quiz date it was asked; NULL = never asked
);
CREATE TABLE IF NOT EXISTS quizzes (
    id          INTEGER PRIMARY KEY,
    quiz_date   TEXT NOT NULL UNIQUE,   -- one quiz per day, so a double-fire can't run two
    quarter     TEXT NOT NULL,          -- calendar quarter, e.g. 2026-Q4
    channel_id  TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'open'
);
CREATE TABLE IF NOT EXISTS quiz_questions (
    quiz_id     INTEGER NOT NULL REFERENCES quizzes(id),
    question_id INTEGER NOT NULL REFERENCES questions(id),
    position    INTEGER NOT NULL,
    message_ts  TEXT,
    posted_at   TEXT,                   -- UTC ISO time; NULL until posted
    closes_at   TEXT,                   -- posted_at + answer window (15 seconds)
    PRIMARY KEY (quiz_id, question_id),
    UNIQUE (quiz_id, position)
);
CREATE TABLE IF NOT EXISTS answers (
    quiz_id       INTEGER NOT NULL,
    question_id   INTEGER NOT NULL,
    slack_user_id TEXT NOT NULL,
    choice_idx    INTEGER NOT NULL,
    is_correct    INTEGER NOT NULL,
    answered_at   TEXT NOT NULL,
    PRIMARY KEY (quiz_id, question_id, slack_user_id),   -- one try per question
    FOREIGN KEY (quiz_id, question_id) REFERENCES quiz_questions(quiz_id, question_id)
);
CREATE INDEX IF NOT EXISTS idx_questions_unused ON questions(used_on);
CREATE INDEX IF NOT EXISTS idx_quizzes_quarter ON quizzes(quarter);
"""

# record_answer results
CORRECT, INCORRECT, DUPLICATE, CLOSED, UNKNOWN = "correct", "incorrect", "duplicate", "closed", "unknown"


class BankExhausted(Exception):
    pass


class QuizExists(Exception):
    pass


def quarter_for(d: date) -> str:
    """Calendar quarter: Jan-Mar Q1, Apr-Jun Q2, Jul-Sep Q3, Oct-Dec Q4."""
    return f"{d.year}-Q{(d.month - 1) // 3 + 1}"


class Store:
    def __init__(self, path: str, points_per_correct: int = 10):
        self.points = points_per_correct
        self._lock = threading.Lock()  # Slack handlers and the scheduler run on separate threads
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.executescript(SCHEMA)

    # ---- question bank -------------------------------------------------
    def load_questions(self, items) -> int:
        """items: dicts with text, choices, answer_idx, category. Existing text is skipped."""
        added = 0
        with self._lock, self._conn as c:
            for q in items:
                cur = c.execute(
                    "INSERT OR IGNORE INTO questions (text, choices, answer_idx, category) VALUES (?, ?, ?, ?)",
                    (q["text"], json.dumps(q["choices"]), q["answer_idx"], q.get("category")),
                )
                added += cur.rowcount
        return added

    def unused_count(self) -> int:
        with self._lock:
            return self._conn.execute("SELECT COUNT(*) FROM questions WHERE used_on IS NULL").fetchone()[0]

    # ---- quiz lifecycle ------------------------------------------------
    def create_quiz(self, quiz_date: date, channel_id: str, n: int) -> int:
        """Pick n never-asked questions at random and mark them used, in one transaction."""
        with self._lock, self._conn as c:
            if c.execute("SELECT 1 FROM quizzes WHERE quiz_date = ?", (quiz_date.isoformat(),)).fetchone():
                raise QuizExists(quiz_date.isoformat())
            ids = [r[0] for r in c.execute("SELECT id FROM questions WHERE used_on IS NULL")]
            if len(ids) < n:
                raise BankExhausted(f"{len(ids)} unused questions left, need {n}")
            picked = random.sample(ids, n)
            quiz_id = c.execute(
                "INSERT INTO quizzes (quiz_date, quarter, channel_id) VALUES (?, ?, ?)",
                (quiz_date.isoformat(), quarter_for(quiz_date), channel_id),
            ).lastrowid
            for pos, qid in enumerate(picked, start=1):
                c.execute("INSERT INTO quiz_questions (quiz_id, question_id, position) VALUES (?, ?, ?)",
                          (quiz_id, qid, pos))
                c.execute("UPDATE questions SET used_on = ? WHERE id = ?", (quiz_date.isoformat(), qid))
            return quiz_id

    def get_quiz_question(self, quiz_id: int, position: int) -> dict:
        with self._lock:
            r = self._conn.execute(
                """SELECT q.id, q.text, q.choices, q.answer_idx, q.category,
                          qq.position, qq.message_ts, qq.posted_at, qq.closes_at
                   FROM quiz_questions qq JOIN questions q ON q.id = qq.question_id
                   WHERE qq.quiz_id = ? AND qq.position = ?""",
                (quiz_id, position),
            ).fetchone()
        d = dict(r)
        d["choices"] = json.loads(d["choices"])
        return d

    def mark_posted(self, quiz_id: int, question_id: int, message_ts: str, posted_at: datetime, closes_at: datetime):
        with self._lock, self._conn as c:
            c.execute(
                "UPDATE quiz_questions SET message_ts = ?, posted_at = ?, closes_at = ? WHERE quiz_id = ? AND question_id = ?",
                (message_ts, posted_at.isoformat(), closes_at.isoformat(), quiz_id, question_id),
            )

    def close_quiz(self, quiz_id: int):
        with self._lock, self._conn as c:
            c.execute("UPDATE quizzes SET status = 'closed' WHERE id = ?", (quiz_id,))

    def quiz_quarter(self, quiz_id: int) -> str:
        with self._lock:
            return self._conn.execute("SELECT quarter FROM quizzes WHERE id = ?", (quiz_id,)).fetchone()[0]

    # ---- answers -------------------------------------------------------
    def record_answer(self, quiz_id: int, question_id: int, user_id: str, choice_idx: int, now: datetime) -> str:
        """The 5-minute deadline is enforced here, against the stored close time, so a slow
        or restarted scheduler can never let a late answer count."""
        with self._lock, self._conn as c:
            r = c.execute(
                """SELECT qq.closes_at, q.answer_idx FROM quiz_questions qq
                   JOIN questions q ON q.id = qq.question_id
                   WHERE qq.quiz_id = ? AND qq.question_id = ?""",
                (quiz_id, question_id),
            ).fetchone()
            if r is None or r["closes_at"] is None:
                return UNKNOWN
            if now > datetime.fromisoformat(r["closes_at"]):
                return CLOSED
            correct = int(choice_idx == r["answer_idx"])
            cur = c.execute(
                """INSERT OR IGNORE INTO answers
                   (quiz_id, question_id, slack_user_id, choice_idx, is_correct, answered_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (quiz_id, question_id, user_id, choice_idx, correct, now.isoformat()),
            )
            if cur.rowcount == 0:
                return DUPLICATE
            return CORRECT if correct else INCORRECT

    def question_stats(self, quiz_id: int, question_id: int) -> tuple[int, int]:
        """(number who answered, number correct)"""
        with self._lock:
            r = self._conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(is_correct), 0) FROM answers WHERE quiz_id = ? AND question_id = ?",
                (quiz_id, question_id),
            ).fetchone()
        return r[0], r[1]

    # ---- scoring -------------------------------------------------------
    def daily_scores(self, quiz_id: int) -> list[tuple[str, int]]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT slack_user_id, SUM(is_correct) * ? AS pts FROM answers
                   WHERE quiz_id = ? GROUP BY slack_user_id HAVING pts > 0
                   ORDER BY pts DESC, slack_user_id""",
                (self.points, quiz_id),
            ).fetchall()
        return [(r[0], r[1]) for r in rows]

    def daily_winners(self, quiz_id: int) -> tuple[int, list[str]]:
        """Top score and everyone who hit it. No speed bonus, so ties are co-winners."""
        scores = self.daily_scores(quiz_id)
        if not scores:
            return 0, []
        top = scores[0][1]
        return top, [u for u, p in scores if p == top]

    def quarter_leaderboard(self, quarter: str, limit: int = 10) -> list[tuple[str, int]]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT a.slack_user_id, SUM(a.is_correct) * ? AS pts
                   FROM answers a JOIN quizzes z ON z.id = a.quiz_id
                   WHERE z.quarter = ? GROUP BY a.slack_user_id HAVING pts > 0
                   ORDER BY pts DESC, a.slack_user_id LIMIT ?""",
                (self.points, quarter, limit),
            ).fetchall()
        return [(r[0], r[1]) for r in rows]

    def user_quarter_points(self, quarter: str, user_id: str) -> int:
        with self._lock:
            r = self._conn.execute(
                """SELECT COALESCE(SUM(a.is_correct), 0) * ? FROM answers a
                   JOIN quizzes z ON z.id = a.quiz_id
                   WHERE z.quarter = ? AND a.slack_user_id = ?""",
                (self.points, quarter, user_id),
            ).fetchone()
        return r[0]
