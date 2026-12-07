"""Trivia Bot entry point: Slack Bolt app (Socket Mode) plus the Tue/Thu 9:30 AM ET schedule.

Run:  python app.py
"""
import logging
import re

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler

import config
import db
from quiz import TriviaRunner, format_leaderboard, utcnow

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

ANSWER_REPLIES = {
    db.CORRECT: f"✅ Correct! +{config.POINTS_PER_CORRECT} pts",
    db.INCORRECT: "❌ Not quite. The answer is revealed when the question closes.",
    db.DUPLICATE: "You already answered this one. One try per question.",
    db.CLOSED: f"⏰ Time's up. Answers have to come in within {config.ANSWER_SECONDS} seconds of the question posting.",
    db.UNKNOWN: "That question isn't active.",
}

HELP = ("*/trivia leaderboard*: this quarter's standings\n"
        "*/trivia me*: your points this quarter\n"
        "Trivia runs Tuesdays and Thursdays at 9:30 AM ET. Points reset each calendar quarter.")


def main():
    config.require_slack_settings()
    store = db.Store(config.DB_PATH, config.POINTS_PER_CORRECT)
    app = App(token=config.SLACK_BOT_TOKEN)
    scheduler = BackgroundScheduler(timezone=config.TZ)
    runner = TriviaRunner(store, app.client, scheduler, config.TRIVIA_CHANNEL_ID)

    @app.action(re.compile(r"^trivia_answer_\d$"))
    def on_answer(ack, body, respond):
        ack()
        quiz_id, question_id, choice = (int(x) for x in body["actions"][0]["value"].split(":"))
        result = store.record_answer(quiz_id, question_id, body["user"]["id"], choice, utcnow())
        respond(text=ANSWER_REPLIES[result], response_type="ephemeral", replace_original=False)

    @app.command("/trivia")
    def on_command(ack, command, respond):
        ack()
        arg = (command.get("text") or "").strip().lower()
        quarter = runner.current_quarter()
        if arg in ("", "leaderboard", "lb"):
            respond(format_leaderboard(store.quarter_leaderboard(quarter), quarter))
        elif arg == "me":
            pts = store.user_quarter_points(quarter, command["user_id"])
            respond(f"You have *{pts} pts* in {quarter}.")
        elif arg in ("bank", "start"):
            if command["user_id"] not in config.TRIVIA_ADMINS:
                respond("That command is for trivia admins.")
            elif arg == "bank":
                respond(f"{store.unused_count()} unused questions, about "
                        f"{runner.bank_runway_weeks() / 52:.1f} years of quizzes.")
            else:
                respond("Starting today's quiz now.")
                runner.start_quiz()
        else:
            respond(HELP)

    scheduler.add_job(
        runner.start_quiz,
        CronTrigger(day_of_week=config.SCHEDULE_DAYS, hour=config.SCHEDULE_HOUR,
                    minute=config.SCHEDULE_MINUTE, timezone=config.TZ),
        id="trivia-start", misfire_grace_time=300, coalesce=True, replace_existing=True,
    )
    scheduler.start()
    runner.warn_if_low_bank()
    logging.getLogger("trivia").info("Next quiz: %s", scheduler.get_job("trivia-start").next_run_time)
    SocketModeHandler(app, config.SLACK_APP_TOKEN).start()


if __name__ == "__main__":
    main()
