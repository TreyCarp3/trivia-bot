"""Runs one quiz: posts questions, closes each after 15 seconds, announces the results.

Takes a Slack WebClient and an APScheduler scheduler, so it has no import-time
dependency on either and the message builders can be tested on their own.
"""
import logging
from datetime import datetime, timezone

import config
from db import BankExhausted, QuizExists, Store, quarter_for

log = logging.getLogger("trivia")
LETTERS = "ABCD"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def question_blocks(quiz_id: int, q: dict, total: int) -> list:
    header = f"*Question {q['position']} of {total}*"
    if q.get("category"):
        header += f"  ·  _{q['category']}_"
    return [
        {"type": "section", "text": {"type": "mrkdwn", "text": f"{header}\n{q['text']}"}},
        {
            "type": "actions",
            "block_id": f"trivia_{quiz_id}_{q['id']}",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": f"{LETTERS[i]}. {c}"[:75]},
                    "action_id": f"trivia_answer_{i}",
                    "value": f"{quiz_id}:{q['id']}:{i}",
                }
                for i, c in enumerate(q["choices"])
            ],
        },
        {"type": "context", "elements": [{"type": "mrkdwn", "text":
            f"⏱️ *{config.ANSWER_SECONDS} seconds* to answer · {config.POINTS_PER_CORRECT} pts if correct · one try"}]},
    ]


def closed_blocks(q: dict, total: int, answered: int, correct: int) -> list:
    i = q["answer_idx"]
    return [
        {"type": "section", "text": {"type": "mrkdwn", "text":
            f"*Question {q['position']} of {total}* (closed)\n{q['text']}\n\n✅ *{LETTERS[i]}. {q['choices'][i]}*"}},
        {"type": "context", "elements": [{"type": "mrkdwn", "text": f"{correct} of {answered} got it right"}]},
    ]


def format_leaderboard(rows: list[tuple[str, int]], quarter: str) -> str:
    if not rows:
        return f"*{quarter} leaderboard:* no points yet."
    lines = [f"*{quarter} leaderboard*"]
    for rank, (user, pts) in enumerate(rows, start=1):
        lines.append(f"{rank}. <@{user}>: {pts} pts")
    return "\n".join(lines)


def format_winners(top: int, winners: list[str]) -> str:
    if not winners:
        return "No correct answers today. Better luck next time!"
    names = ", ".join(f"<@{u}>" for u in winners)
    label = "Today's winner" if len(winners) == 1 else "Today's co-winners"
    return f"🏆 *{label}:* {names} with {top} pts!"


class TriviaRunner:
    def __init__(self, store: Store, client, scheduler, channel_id: str):
        self.store = store
        self.client = client
        self.scheduler = scheduler
        self.channel = channel_id
        self.n = config.QUESTIONS_PER_QUIZ

    def start_quiz(self, now: datetime | None = None):
        now = now or utcnow()
        quiz_date = now.astimezone(config.TZ).date()
        try:
            quiz_id = self.store.create_quiz(quiz_date, self.channel, self.n)
        except QuizExists:
            log.info("Quiz for %s already exists; skipping", quiz_date)
            return
        except BankExhausted as e:
            log.error("Question bank exhausted: %s", e)
            self.client.chat_postMessage(channel=self.channel,
                                         text="Trivia is out of fresh questions today. An admin needs to add more to the bank.")
            return

        spacing = config.QUESTION_SPACING
        self.client.chat_postMessage(channel=self.channel, text=(
            f"🧠 *Trivia time!* {self.n} questions, {config.POINTS_PER_CORRECT} pts each. "
            f"One try per question, and you have {config.ANSWER_SECONDS} seconds to answer each one, so be quick! "
            f"First question in {int(config.QUESTION_SPACING.total_seconds())} seconds."
        ))
        now = now + spacing  # brief heads-up so people can get to the channel
        for pos in range(1, self.n + 1):
            self.scheduler.add_job(self.post_question, "date", run_date=now + spacing * (pos - 1),
                                   args=[quiz_id, pos], id=f"trivia-{quiz_id}-post-{pos}",
                                   misfire_grace_time=60)
        self.warn_if_low_bank()

    def post_question(self, quiz_id: int, pos: int):
        q = self.store.get_quiz_question(quiz_id, pos)
        posted_at = utcnow()
        closes_at = posted_at + config.ANSWER_WINDOW
        resp = self.client.chat_postMessage(channel=self.channel, text=f"Question {pos}: {q['text']}",
                                            blocks=question_blocks(quiz_id, q, self.n))
        self.store.mark_posted(quiz_id, q["id"], resp["ts"], posted_at, closes_at)
        self.scheduler.add_job(self.close_question, "date", run_date=closes_at + config.REVEAL_DELAY,
                               args=[quiz_id, pos], id=f"trivia-{quiz_id}-close-{pos}",
                               misfire_grace_time=600)

    def close_question(self, quiz_id: int, pos: int):
        q = self.store.get_quiz_question(quiz_id, pos)
        answered, correct = self.store.question_stats(quiz_id, q["id"])
        self.client.chat_update(channel=self.channel, ts=q["message_ts"], text=f"Question {pos} closed",
                                blocks=closed_blocks(q, self.n, answered, correct))
        if pos == self.n:
            self.finish_quiz(quiz_id)

    def finish_quiz(self, quiz_id: int):
        top, winners = self.store.daily_winners(quiz_id)
        quarter = self.store.quiz_quarter(quiz_id)
        board = self.store.quarter_leaderboard(quarter)
        self.client.chat_postMessage(channel=self.channel,
                                     text=f"{format_winners(top, winners)}\n\n{format_leaderboard(board, quarter)}")
        self.store.close_quiz(quiz_id)

    def bank_runway_weeks(self) -> float:
        return self.store.unused_count() / (self.n * config.QUIZZES_PER_WEEK)

    def warn_if_low_bank(self):
        weeks = self.bank_runway_weeks()
        if weeks < 26:
            log.warning("Question bank has about %.0f weeks of unused questions left. Add more.", weeks)

    def current_quarter(self) -> str:
        return quarter_for(utcnow().astimezone(config.TZ).date())
