# Trivia Bot

A Slack trivia game that runs Tuesdays and Thursdays at 9:30 AM ET.

## Rules

- 5 questions per quiz, posted one every 5 minutes: 9:30, 9:35, 9:40, 9:45 and 9:50.
- Each question closes **5 minutes after it posts**. A late click gets "Time's up."
- One try per question. A correct answer is worth **10 pts**. There's no speed bonus.
- The **daily winner** is whoever has the most points. Tied players are co-winners.
- The **quarterly tally** builds across quizzes and resets each calendar quarter (Jan–Mar, Apr–Jun, Jul–Sep, Oct–Dec).
- Questions come from a curated bank and are **never repeated**. The bank must hold at least
  **1,560 questions** (5/day × 2 days/week × 52 weeks × 3 years).
- No holiday skipping.

To post all five questions at 9:30 instead (all closing at 9:35), set `QUESTION_SPACING_MINUTES=0`.

## Files

| File | What it does |
|---|---|
| `app.py` | Slack Bolt app (Socket Mode), button handler, `/trivia` command, Tue/Thu 9:30 ET schedule |
| `quiz.py` | Runs one quiz: posts each question, closes it, reveals the answer, posts winner and leaderboard |
| `db.py` | SQLite storage, no-repeat question picking, 5-minute check, scoring |
| `bank.py` | Validate and load question bank files; check years of runway |
| `config.py` | Rules and schedule; reads secrets from environment variables |
| `questions/*.json` | Draft question bank: 1,676 questions in 10 categories (3.2 years with no repeats) |
| `question-review.csv` | Review sheet for the draft bank (opens in Excel) |
| `tests/fixtures/sample_bank.json` | 25 test questions, used only by the tests |
| `slack-manifest.yaml` | Creates the Slack app with the right scopes and settings |

## Setup

1. **Create the Slack app.** At api.slack.com/apps, choose *Create New App > From a manifest* and paste
   `slack-manifest.yaml`. Your workspace admins will likely need to approve the install.
2. **Get tokens.** Install the app to get the bot token (`xoxb-`). Under *Basic Information > App-Level Tokens*,
   create a token with the `connections:write` scope (`xapp-`).
3. **Invite the bot** to your trivia channel (`/invite @Trivia Bot`) and copy the channel ID.
4. **Install dependencies** through your approved package registry:
   ```bash
   python3 -m pip install -r requirements.txt
   ```
5. **Set environment variables** (see `.env.example`). Keep tokens in your secrets manager. The app reads
   environment variables directly; it does not load `.env` on its own.
6. **Load the question bank:**
   ```bash
   python3 bank.py load questions/*.json
   ```
   This refuses a bank under 1,560 questions. Use `--allow-small` with a separate `TRIVIA_DB_PATH` for testing.
7. **Run:**
   ```bash
   python3 app.py
   ```

## Commands

- `/trivia leaderboard`: this quarter's top 10
- `/trivia me`: your points this quarter
- `/trivia bank` (admins): unused questions and years of runway left
- `/trivia start` (admins): start today's quiz now, for testing. Only one quiz can run per day.

## Reviewing the draft bank

The draft bank in `questions/` was written by AI and needs a person to review it before it goes live.
`question-review.csv` lists every question. 179 rows are flagged in the **Flags** column:

- **Writer unsure (117):** a fact the writer was less than certain of, or a question where a second answer could be argued.
- **Sensitive history topic (68):** wars, slavery, assassinations and similar subjects. These are standard trivia,
  but confirm they fit your channel.
- **Guideline that could change (2):** USDA food-safety temperatures.

Review the flagged rows first, then spot-check the rest. Mark each row Keep, Fix or Cut, and apply the changes
to the matching `questions/<file>.json` entry (the **ID** column gives file and position). Then rerun
`python3 bank.py validate questions/*.json`. There are 116 spare questions above the 1,560 minimum, so you can
cut some without falling short.

## Writing the bank

Each entry looks like this:

```json
{"text": "What is the capital of Australia?", "choices": ["Sydney", "Canberra", "Melbourne", "Perth"], "answer": "Canberra", "category": "Geography"}
```

Every question is multiple choice with exactly 4 options and must be workplace appropriate.

`bank.py validate` checks for repeated questions (ignoring case and punctuation), answers that don't match a
choice, any question without exactly 4 choices, and choices too long for a Slack button. It also shows how often
each letter is the right answer, so you can keep the answers spread across A–D.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

The tests use only the Python standard library. They cover the no-repeat rule, the 5-minute window, one try
per question, co-winners, the calendar-quarter reset and a full simulated quiz.

## Before production

- **Restarts:** scheduled close jobs live in memory. If the app restarts during the 25-minute quiz, answers
  are still cut off on time (the database enforces the deadline), but that day's reveal and results
  message won't post. Use APScheduler's SQLAlchemy job store, or run one process only and avoid deploying
  during 9:30–9:55 Tue/Thu.
- **Database:** SQLite is fine for a single always-on process. Use Postgres if you run more than one instance.
- **Hosting:** Socket Mode needs one always-on process (a container or VM), with no public URL.
