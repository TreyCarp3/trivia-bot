"""Question bank tools.

  python bank.py validate questions/*.json    check files; fails if under 1,560 questions
  python bank.py load questions/*.json        validate, then add new questions to the database
  python bank.py status                       unused questions and years of runway

Bank file format (JSON list):
  {"text": "...?", "choices": ["A", "B", "C", "D"], "answer": "B", "category": "Geography"}
"answer" is the exact text of the correct choice, which is harder to get wrong than an index.
"""
import argparse
import json
import re
import sys
from collections import Counter

import config
from db import Store


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def read_bank(paths):
    """Returns (questions, errors). Questions are ready for Store.load_questions."""
    questions, errors, seen = [], [], {}
    for path in paths:
        with open(path, encoding="utf-8") as f:
            items = json.load(f)
        for n, item in enumerate(items, start=1):
            where = f"{path} #{n}"
            text = (item.get("text") or "").strip()
            choices = [str(c).strip() for c in item.get("choices") or []]
            answer = str(item.get("answer", "")).strip()
            if not text:
                errors.append(f"{where}: missing text")
                continue
            if len(choices) != 4:
                errors.append(f"{where}: needs exactly 4 choices, has {len(choices)}")
            if len({_norm(c) for c in choices}) != len(choices):
                errors.append(f"{where}: duplicate choices")
            if any(len(c) > 70 for c in choices):
                errors.append(f"{where}: a choice is over 70 characters (Slack buttons cut off at 75)")
            if answer not in choices:
                errors.append(f"{where}: answer {answer!r} is not one of the choices")
                continue
            key = _norm(text)
            if key in seen:
                errors.append(f"{where}: repeats the question at {seen[key]}")
                continue
            seen[key] = where
            questions.append({"text": text, "choices": choices, "answer_idx": choices.index(answer),
                              "category": item.get("category")})
    return questions, errors


def report(questions):
    total = len(questions)
    years = total / (config.QUESTIONS_PER_QUIZ * config.QUIZZES_PER_WEEK * 52)
    print(f"{total} valid questions = {years:.1f} years without a repeat (minimum {config.MIN_BANK_SIZE} for "
          f"{config.NO_REPEAT_YEARS} years)")
    if questions:
        pos = Counter(q["answer_idx"] for q in questions)
        print("Correct-answer position: " + ", ".join(f"{'ABCD'[i]} {pos[i] * 100 // total}%" for i in sorted(pos)))
        cats = Counter(q["category"] or "(none)" for q in questions)
        print("Categories: " + ", ".join(f"{c} {k}" for c, k in cats.most_common()))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=["validate", "load", "status"])
    p.add_argument("files", nargs="*")
    p.add_argument("--allow-small", action="store_true", help="skip the 1,560 minimum (for test banks)")
    args = p.parse_args()

    if args.command == "status":
        store = Store(config.DB_PATH)
        unused = store.unused_count()
        print(f"{unused} unused questions, about {unused / (config.QUESTIONS_PER_QUIZ * config.QUIZZES_PER_WEEK * 52):.1f} years left")
        return 0

    if not args.files:
        p.error("give one or more bank files")
    questions, errors = read_bank(args.files)
    for e in errors:
        print("ERROR", e)
    report(questions)
    if len(questions) < config.MIN_BANK_SIZE and not args.allow_small:
        errors.append("too small")
        print(f"ERROR bank needs at least {config.MIN_BANK_SIZE} questions for {config.NO_REPEAT_YEARS} years "
              f"with no repeats; it has {len(questions)}. Use --allow-small for a test bank.")
    if errors:
        return 1
    if args.command == "load":
        added = Store(config.DB_PATH).load_questions(questions)
        print(f"Added {added} new questions to {config.DB_PATH} ({len(questions) - added} were already there)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
