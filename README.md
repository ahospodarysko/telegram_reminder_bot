# Telegram Reminder Bot

A Telegram bot for timed reminders. Save a note with a deadline and the bot pings you
**24 hours before** and **2 hours before** the deadline.
Reminders can be **one-time**, **weekly** — repeating on the same weekday and time each
week, with the same 24h/2h pings — **monthly** — repeating on the same day each month
until you stop it — or a dateless **note** (a grocery list, anything not to forget) that
nudges you **every 2 hours** until you close it.
The interface is available in **English and Ukrainian** — chosen on `/start` and
changeable anytime with `/language`.

Example — *"Doctor appointment"* due **21 Jun 16:00** → pings at 20 Jun 16:00 and
21 Jun 14:00. (If a reminder is created too close to the deadline for those offsets,
a single at-deadline ping fires instead.)

All times are stored in UTC and shown in your timezone. The bot is button-driven: you
tap rather than type for almost everything.

## How it works

- **First contact:** Telegram shows a built-in **START** button on a new chat. Tapping
  it sends `/start`, which gives the bot your `chat_id` (the handle it uses to message
  you) and shows a language picker (English / Українська). No phone number is requested.
- **Language:** stored per user. All messages, menus, and date displays are localized,
  and date *input* accepts month names in either language (`June 21` or `21 червня`).
- **Timezone:** right after choosing a language on first contact, a new user is asked
  to set their timezone — tap **📍 Share your timezone** to detect it automatically
  (resolved offline via `timezonefinder`, no external API call), or type an IANA name
  (e.g. `Europe/Kyiv`) instead. Until then, new accounts default to `DEFAULT_TZ` (or
  the host machine's timezone) — every reminder confirmation shows which zone was used,
  so a wrong default is easy to catch. Change it anytime with `/timezone`, which offers
  the same share-location-or-type choice.
- **Weekly reminders:** pick *Weekly* when creating a reminder and give a weekday and
  time (e.g. `Team sync @ Saturday 11:00`). It pings **24h and 2h before** the
  deadline, same as a one-time reminder (here: Friday 11:00 and Saturday 09:00). The
  deadline is recomputed in local time each cycle, so the time stays stable across DST.
  The series rolls forward automatically each week until you tap **Stop repeating** on
  a ping (or **Close** in `/list`).
- **Monthly reminders:** pick *Monthly* when creating a reminder and give just a day
  (e.g. `Pay rent @ 5`). Every month it pings **48h and 24h ahead** and **at 09:00 on
  the day itself**; short months clamp to the last day (a 31st becomes 28/29 Feb,
  30 Apr…). The deadline is recomputed in local time each cycle, so 09:00 stays 09:00
  across DST. The series rolls forward automatically each month until you tap
  **Stop repeating** on a ping (or **Close** in `/list`).
- **Notes:** pick *Note* when creating a reminder and send just the text — no date.
  The bot nudges you every 2 hours (quiet hours respected) until you tap **✅ Done** on
  a nudge or close it in `/list`. Notes are never auto-deleted.
- **Auto-cleanup:** a one-time reminder whose deadline has passed stays in `/list` for
  **5 days** (with a note showing when it will disappear), then is deleted automatically.
  Weekly and monthly reminders are never auto-deleted — they repeat until stopped.
- **Quiet hours:** no ping fires between **22:00 and 09:00** in the user's local time.
  Any ping that would land in that window is pushed to 09:00 that morning (e.g. a 2h-ahead
  ping for a 10:00 deadline moves from 08:00 to 09:00). If 09:00 would be at or after the
  deadline (e.g. the 05:00 ping for a 07:00 deadline), the ping goes out at 21:00 the
  evening before instead. Pings that collapse onto the same time are de-duplicated.
- **Restart-safe scheduling:** every ping is a row in an `occurrences` table with a
  `sent` flag. A loop runs each minute, fires any unsent ping whose time has passed,
  and marks it sent. A brief outage yields a *late* reminder, never a lost or duplicated
  one — PostgreSQL is the source of truth, reloaded on startup. A late ping that comes
  due during the user's quiet hours is held and delivered at 09:00, not sent at night.

## Project layout

```
bot/
  config.py      # BOT_TOKEN + default timezone resolution
  db.py          # PostgreSQL schema + CRUD (source of truth)
  geo.py         # offline lat/lng -> IANA timezone lookup (the /timezone share-location flow)
  scheduling.py  # pure time logic: offsets, skip-past, tz conversion, parsing, weekly/monthly recurrence
  i18n.py        # English + Ukrainian strings, localized dates, button label sets
  keyboards.py   # reply + inline keyboards (language-aware)
  handlers.py    # commands, menu buttons, free text, inline callbacks
  scheduler.py   # the minute polling loop (sends pings, rolls recurring reminders forward)
  app.py         # builds the Application and runs long-polling
setup_bot.py     # one-time Bot API configuration (commands, menu, name, descriptions)
main.py          # entrypoint: python main.py
tests/           # unit tests for the time-critical logic
```

## Setup

### 1. Create the bot

1. Open [@BotFather](https://t.me/BotFather) in Telegram and send `/newbot`.
2. Follow the prompts; BotFather gives you a **token** like `123456:ABC-DEF...`.

### 2. Configure the environment

```bash
python -m pip install -r requirements.txt
cp .env.example .env
```

Edit `.env` and set `BOT_TOKEN` to your BotFather token, and `DATABASE_URL` to a
PostgreSQL connection string (e.g. `postgresql://user:password@host:5432/reminders`) —
the database itself must already exist; tables are created automatically on first run.
Optionally set `DEFAULT_TZ` (IANA timezone for new users).

The token is read **only** from the environment. Load `.env` into your shell however you
prefer, e.g.:

```bash
set -a; source .env; set +a
```

> **Secret handling:** the token and `DATABASE_URL` are full-access credentials — treat
> them like passwords. Never commit `.env`, paste them into a chat, or print them. If
> the token leaks, revoke it in BotFather. `.env` is gitignored.

### 3. Apply one-time bot configuration

```bash
python setup_bot.py
```

This validates the token (`getMe`) and sets the command menu, menu button, display name,
and descriptions. It is idempotent — re-run it whenever you change those settings.

### 4. Run the bot

The simplest way is `run.sh`, which loads `.env` into the environment and starts the
bot using the project's virtualenv (falling back to `python3` if `.venv` is absent):

```bash
chmod +x run.sh   # first time only
./run.sh
```

Or run it directly, loading `.env` into your shell yourself:

```bash
set -a; source .env; set +a
python main.py
```

The bot connects via long-polling (no public URL needed) and logs to stdout. `Ctrl-C`
stops it. To keep a foreground run going on a laptop, prefix it with `caffeinate -s` so
the machine doesn't sleep.

The bot must stay running to fire reminders. For unattended, always-on hosting (e.g. a
Mac mini server) run it under a process manager — see [`deploy/README.md`](deploy/README.md)
for a ready-made `launchd` setup using `run.sh`.

## Using the bot

Open the bot in Telegram and tap **START**. You'll get a menu:

```
[ ➕ New reminder ] [ 📋 My reminders ]
[ 🌍 Timezone    ] [ ❓ Help         ]
```

- **➕ New reminder** (or `/remind`) → first choose a type:
  - **🔔 Basic** → send `note text @ Month Day HH:MM`, e.g. `Doctor appointment @ June 21 16:00`.
    The year is assumed to be the current one (rolling to next year if that date has already
    passed), and the time is 24-hour.
  - **📅 Weekly** → send `note text @ Weekday HH:MM`, e.g. `Team sync @ Saturday 11:00`.
    It repeats every week — pings 24h and 2h before the deadline, same as Basic.
  - **🔁 Monthly** → send `note text @ Day` (just the day, no time), e.g. `Pay rent @ 5`.
    It repeats every month — pings 48h and 24h ahead and at 09:00 on the day.
  - **📝 Note (every 2h)** → send just the text, e.g. `Buy groceries: milk, bread`.
    The bot nudges you every 2 hours until you close it.

  The bot echoes how it understood the input and lists every scheduled ping time.
- **📋 My reminders** (or `/list`) → each active reminder with an inline **✖ Close**
  button (for a weekly or monthly one, Close stops the series).
- **🌍 Timezone** (or `/timezone [IANA]`) → view or change your timezone; tap
  **📍 Share your timezone** to detect it automatically, or type an IANA name.

### Commands

| Command | Purpose |
|---|---|
| `/start` | Register and show the menu |
| `/remind` | Create a reminder (one-time, weekly, monthly, or note) |
| `/list` | List active reminders (with an inline ✖ Close on each) |
| `/timezone [IANA]` | View or set your timezone |
| `/language` | Switch between English and Ukrainian |
| `/help` | Usage help |

## Tests

```bash
export TEST_DATABASE_URL=postgresql://user:password@localhost:5432/reminders_test
python -m unittest discover -s tests
```

Covers offset computation, past-offset skipping, UTC↔timezone conversion, the "due now"
query, and input parsing — no token or network required. `TEST_DATABASE_URL` must point
at a scratch PostgreSQL database (never production) — the DB-backed tests truncate its
tables before each test.

## Tech

- Python 3.11+ (developed on 3.13)
- [`python-telegram-bot`](https://python-telegram-bot.org/) (async; `[job-queue]` extra)
- PostgreSQL via `psycopg` (v3); `datetime` + `zoneinfo` for timezones
- `timezonefinder` for offline lat/lng → IANA timezone lookup (the /timezone share-location flow)
- Long-polling (`getUpdates`) — works behind NAT, no public endpoint

## License

MIT — see [LICENSE](LICENSE).

## Out of scope

Natural-language dates, customizable offsets, and shared lists are future extensions
(see `telegram-reminder-bot-spec.md` §11). Recurrence beyond weekly/monthly — yearly,
"every N months", or "nth weekday" — is designed for but not yet implemented.
