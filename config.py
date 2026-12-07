"""Settings for Trivia Bot. Secrets come from the environment, never from code."""
import os
from datetime import timedelta
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/New_York")  # schedule follows ET, DST included

# Slack (Socket Mode: bot token xoxb-..., app-level token xapp-...)
SLACK_BOT_TOKEN = os.environ.get("SLACK_BOT_TOKEN", "")
SLACK_APP_TOKEN = os.environ.get("SLACK_APP_TOKEN", "")
TRIVIA_CHANNEL_ID = os.environ.get("TRIVIA_CHANNEL_ID", "")
# Slack user IDs allowed to run "/trivia start" by hand (comma-separated)
TRIVIA_ADMINS = {u.strip() for u in os.environ.get("TRIVIA_ADMINS", "").split(",") if u.strip()}

DB_PATH = os.environ.get("TRIVIA_DB_PATH", "trivia.db")

# Game rules
QUESTIONS_PER_QUIZ = 5
POINTS_PER_CORRECT = 10
# Each question closes this many seconds after it posts. Short on purpose: no time to look answers up.
ANSWER_SECONDS = int(os.environ.get("ANSWER_SECONDS", "15"))
ANSWER_WINDOW = timedelta(seconds=ANSWER_SECONDS)
# Seconds from one question posting to the next. The gap after a question closes is when
# players see the correct answer. Default 30: questions at 9:30:00, 9:30:30 ... 9:32:00.
QUESTION_SPACING = timedelta(seconds=int(os.environ.get("QUESTION_SPACING_SECONDS", "30")))
REVEAL_DELAY = timedelta(seconds=2)  # close + reveal runs this long after the deadline
if QUESTION_SPACING < ANSWER_WINDOW + REVEAL_DELAY + timedelta(seconds=3):
    raise SystemExit("QUESTION_SPACING_SECONDS must be at least ANSWER_SECONDS + 5, "
                     "so each answer is revealed before the next question posts")

# Schedule: Tuesday and Thursday, 9:30 AM ET
SCHEDULE_DAYS = "tue,thu"
SCHEDULE_HOUR = 9
SCHEDULE_MINUTE = 30

# Bank sizing: 5 questions x 2 days x 52 weeks x 3 years = 1,560 with no repeats
QUIZZES_PER_WEEK = 2
NO_REPEAT_YEARS = 3
MIN_BANK_SIZE = QUESTIONS_PER_QUIZ * QUIZZES_PER_WEEK * 52 * NO_REPEAT_YEARS  # 1560


def require_slack_settings():
    missing = [n for n in ("SLACK_BOT_TOKEN", "SLACK_APP_TOKEN", "TRIVIA_CHANNEL_ID") if not globals()[n]]
    if missing:
        raise SystemExit(f"Missing environment variables: {', '.join(missing)} (see .env.example)")
