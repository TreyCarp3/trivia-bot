import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config  # noqa: E402
import db  # noqa: E402
from bank import read_bank  # noqa: E402
from quiz import TriviaRunner  # noqa: E402

UTC = timezone.utc


def make_store(n_questions=20):
    store = db.Store(":memory:", points_per_correct=10)
    store.load_questions([{"text": f"Q{i}?", "choices": ["a", "b", "c", "d"], "answer_idx": i % 4,
                           "category": "Test"} for i in range(n_questions)])
    return store


def open_question(store, quiz_id, pos, posted_at):
    q = store.get_quiz_question(quiz_id, pos)
    store.mark_posted(quiz_id, q["id"], f"ts{pos}", posted_at, posted_at + config.ANSWER_WINDOW)
    return q


class StoreTests(unittest.TestCase):
    def test_quarter_is_calendar_quarter(self):
        self.assertEqual(db.quarter_for(date(2026, 3, 31)), "2026-Q1")
        self.assertEqual(db.quarter_for(date(2026, 4, 1)), "2026-Q2")
        self.assertEqual(db.quarter_for(date(2026, 12, 3)), "2026-Q4")

    def test_questions_never_repeat_until_bank_runs_out(self):
        store = make_store(12)
        seen = set()
        for d in (date(2026, 1, 6), date(2026, 1, 8)):
            qid = store.create_quiz(d, "C1", 5)
            for pos in range(1, 6):
                seen.add(store.get_quiz_question(qid, pos)["id"])
        self.assertEqual(len(seen), 10)
        self.assertEqual(store.unused_count(), 2)
        with self.assertRaises(db.BankExhausted):
            store.create_quiz(date(2026, 1, 13), "C1", 5)

    def test_one_quiz_per_day(self):
        store = make_store()
        store.create_quiz(date(2026, 1, 6), "C1", 5)
        with self.assertRaises(db.QuizExists):
            store.create_quiz(date(2026, 1, 6), "C1", 5)

    def test_fifteen_second_window_and_one_try(self):
        self.assertEqual(config.ANSWER_WINDOW, timedelta(seconds=15))
        store = make_store()
        quiz = store.create_quiz(date(2026, 1, 6), "C1", 5)
        t0 = datetime(2026, 1, 6, 14, 30, tzinfo=UTC)
        q = open_question(store, quiz, 1, t0)
        right, wrong = q["answer_idx"], (q["answer_idx"] + 1) % 4
        self.assertEqual(store.record_answer(quiz, q["id"], "U1", right, t0 + timedelta(seconds=14)), db.CORRECT)
        self.assertEqual(store.record_answer(quiz, q["id"], "U1", wrong, t0 + timedelta(seconds=5)), db.DUPLICATE)
        self.assertEqual(store.record_answer(quiz, q["id"], "U2", wrong, t0 + timedelta(seconds=15)), db.INCORRECT)
        self.assertEqual(store.record_answer(quiz, q["id"], "U3", right, t0 + timedelta(seconds=16)), db.CLOSED)
        self.assertEqual(store.record_answer(quiz, q["id"], "U4", right, t0 + timedelta(minutes=2)), db.CLOSED)
        self.assertEqual(store.question_stats(quiz, q["id"]), (2, 1))

    def test_unposted_question_is_not_answerable(self):
        store = make_store()
        quiz = store.create_quiz(date(2026, 1, 6), "C1", 5)
        q = store.get_quiz_question(quiz, 2)
        self.assertEqual(store.record_answer(quiz, q["id"], "U1", 0, datetime.now(UTC)), db.UNKNOWN)

    def test_daily_winner_ties_are_co_winners(self):
        store = make_store()
        quiz = store.create_quiz(date(2026, 1, 6), "C1", 5)
        t0 = datetime(2026, 1, 6, 14, 30, tzinfo=UTC)
        for pos in (1, 2):
            q = open_question(store, quiz, pos, t0)
            store.record_answer(quiz, q["id"], "U1", q["answer_idx"], t0)
            store.record_answer(quiz, q["id"], "U2", q["answer_idx"], t0)
            store.record_answer(quiz, q["id"], "U3", (q["answer_idx"] + 1) % 4, t0)
        self.assertEqual(store.daily_winners(quiz), (20, ["U1", "U2"]))

    def test_no_correct_answers_means_no_winner(self):
        store = make_store()
        quiz = store.create_quiz(date(2026, 1, 6), "C1", 5)
        self.assertEqual(store.daily_winners(quiz), (0, []))

    def test_quarter_tally_builds_then_resets(self):
        store = make_store(30)
        t = datetime(2026, 1, 1, tzinfo=UTC)
        for d in (date(2026, 3, 26), date(2026, 3, 31), date(2026, 4, 2)):
            quiz = store.create_quiz(d, "C1", 5)
            q = open_question(store, quiz, 1, t)
            store.record_answer(quiz, q["id"], "U1", q["answer_idx"], t)
        self.assertEqual(store.quarter_leaderboard("2026-Q1"), [("U1", 20)])
        self.assertEqual(store.user_quarter_points("2026-Q2", "U1"), 10)
        self.assertEqual(store.user_quarter_points("2026-Q3", "U1"), 0)


class FakeClient:
    def __init__(self):
        self.posts, self.updates = [], []

    def chat_postMessage(self, **kw):
        self.posts.append(kw)
        return {"ts": f"ts{len(self.posts)}"}

    def chat_update(self, **kw):
        self.updates.append(kw)


class FakeScheduler:
    def __init__(self):
        self.jobs = []

    def add_job(self, fn, trigger, run_date, args, **kw):
        self.jobs.append((run_date, fn, args))

    def run_all(self):
        while self.jobs:
            self.jobs.sort(key=lambda j: j[0])
            _, fn, args = self.jobs.pop(0)
            fn(*args)


class RunnerTests(unittest.TestCase):
    def test_full_quiz_flow(self):
        store, client, sched = make_store(), FakeClient(), FakeScheduler()
        runner = TriviaRunner(store, client, sched, "C1")
        runner.start_quiz(now=datetime(2026, 12, 8, 14, 30, tzinfo=UTC))  # Tue 9:30 AM ET
        post_times = sorted(j[0] for j in sched.jobs)
        self.assertEqual([t.astimezone(config.TZ).strftime("%H:%M:%S") for t in post_times],
                         ["09:30:30", "09:31:00", "09:31:30", "09:32:00", "09:32:30"])
        self.assertIn("15 seconds", client.posts[0]["text"])
        sched.run_all()
        question_note = client.posts[1]["blocks"][-1]["elements"][0]["text"]
        self.assertIn("15 seconds", question_note)
        self.assertEqual(len(client.posts), 1 + 5 + 1)  # intro, 5 questions, results
        self.assertEqual(len(client.updates), 5)  # each question closed and answer revealed
        self.assertIn("No correct answers", client.posts[-1]["text"])
        self.assertIn("2026-Q4", client.posts[-1]["text"])

    def test_empty_bank_posts_notice(self):
        store, client, sched = make_store(3), FakeClient(), FakeScheduler()
        TriviaRunner(store, client, sched, "C1").start_quiz(now=datetime(2026, 12, 8, 14, 30, tzinfo=UTC))
        self.assertEqual(sched.jobs, [])
        self.assertIn("out of fresh questions", client.posts[0]["text"])


class BankTests(unittest.TestCase):
    def test_sample_bank_is_valid(self):
        qs, errors = read_bank([str(Path(__file__).resolve().parent / "fixtures" / "sample_bank.json")])
        self.assertEqual(errors, [])
        self.assertEqual(len(qs), 25)

    def test_min_bank_size_is_three_years(self):
        self.assertEqual(config.MIN_BANK_SIZE, 1560)


if __name__ == "__main__":
    unittest.main()
