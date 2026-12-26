# SolarFlow AI — Running Guide (details)

The short version is in the [README](../README.md). This file has the full
Telegram setup, fixed-date runs, tests, the file map, and troubleshooting.

## Environment variables (`.env`, git-ignored; never commit it)

| Variable | What it is |
|---|---|
| `ANTHROPIC_API_KEY` | Your Anthropic API key |
| `ANTHROPIC_MODEL` | A model available to your key, e.g. `claude-haiku-5-5` (used in our tests) |
| `TELEGRAM_BOT_TOKEN` | Your bot token from [@BotFather](https://t.me/BotFather) |
| `FACTORY_URL` | Controller address, normally `http://127.0.0.1:5000` |
| `MANAGER_KEY` | Shared secret between the bot and the controller |
| `MANAGER_USER_ID` | Optional: your numeric Telegram user ID; only you can approve, and forecast alerts go to you |
| `MONITOR_MINUTES` | Optional: minutes between re-checks of approved plans (default 60, `0` = off) |
| `CHANGE_POLL_SECONDS` | Optional: seconds between checks for dashboard changes and automatic messages (order done, at risk, morning summary; default 30, `0` = off) |
| `DASHBOARD_URL` | Optional: the dashboard link the bot sends in its first message (default `FACTORY_URL/dashboard`; use a public address so it opens on a phone) |
| `BOT_LANGUAGE` | Optional: `ar` (default) or `en`, the language used before the manager writes |

Generate `MANAGER_KEY` once with
`python -c "import secrets; print(secrets.token_urlsafe(32))"`. The agent never
reads it.

## Full demo with the Telegram bot

Run every command from the project root with the virtual environment active.
Use three terminals.

**Terminal 1: factory controller** (state is in memory; do not restart it
mid-demo):

```bash
flask --app src/controller run
```

Dashboard: <http://127.0.0.1:5000/dashboard>. **Go to date and time** moves the
simulated clock forward; **Reset** returns to the start.

**Terminal 2: seed orders** (deadlines shift to the coming days; re-running
never duplicates):

```bash
python src/seed.py --start now
curl -X POST http://127.0.0.1:5000/solar/sync
```

`--batch 2`, `--batch 3`, or `--batch all` seeds the other batches (20 orders).

For a repeatable recording, use a fixed time for both:
`python src/seed.py --start 2026-12-16T08:00` and
`curl -X POST http://127.0.0.1:5000/reset -H "Content-Type: application/json" -d "{\"clock\":\"2026-12-16T08:00\"}"`.
The terminal demo takes `python src/cli.py --start 2026-12-16T08:00`.

**Terminal 3: Telegram bot**

```bash
python src/telegram_bot.py
```

In Telegram: `/start`, then `Plan all active orders`, then press **Approve**.
Advance time from the dashboard or with:

```bash
curl -X POST http://127.0.0.1:5000/tick -H "Content-Type: application/json" -d "{\"hours\":3}"
curl http://127.0.0.1:5000/schedule
curl http://127.0.0.1:5000/history
curl http://127.0.0.1:5000/commands
```

An order that is not yet queued changes at once, and a plan made before the
change can no longer be approved. An order that is already queued is changed
or cancelled through a replacement plan: its unstarted jobs are withdrawn and
the order changes only after the manager approves; started jobs still finish.
To drop several queued orders, the agent calls `cancel_orders` once with all
their IDs, so it builds one replacement plan for the whole batch instead of a
replan per order. Orders from different approved plans cannot share a batch.

### Solar forecast decreases

With `MANAGER_USER_ID` set, the bot watches the **latest approved plan** (older
approved plans are ignored). A simulated weather event and a real Open-Meteo
forecast change are handled the same way. The bot sends one notice only when
all of these are true:

1. an approved plan is queued, and some of its jobs have not started;
2. for a weather event: the event covers at least one working hour that an
   unstarted order could still use before its deadline;
3. those same unstarted jobs, at their current hours, get at least 10% less
   solar under the new forecast than under the forecast the plan was approved with.

Anything else (more sun, a smaller drop, no approved plan, nothing left to
start, a forecast that cannot be fetched) is silent. Each change is reported
once, also after a restart; changes made while the bot was off are skipped.
Weather events are checked within `CHANGE_POLL_SECONDS` (30 s), the real
forecast every `MONITOR_MINUTES` (real minutes, not simulated time).

The notice starts with "The solar forecast changed for approved plan PLAN-…"
and compares three whole-plan rows, all computed in Python (cost, CO2, solar
kWh, grid kWh, on time, late):

- **Old plan**: the plan exactly as approved;
- **If we stay on the current plan**: the same jobs under the new forecast;
- **New plan**: the best replacement for the unstarted jobs. Plans are ranked by
  fewest orders that cannot be scheduled, then fewest late orders weighted by
  priority (P1 = 10, P2 = 3, P3 = 1), then late hours, grid kWh, cost, and CO2.
  Deadlines never change. Delayed orders are listed as
  `ORD-12 · P1 · deadline … · finishes … · 3h late`, and orders that cannot be
  scheduled are listed separately.

Work that already started keeps its original figures in every row. If the
new plan is worse, the notice says that staying is better. The agent writes
the wording in the manager's language and copies the numbers. If it fails or
changes a number, a fixed Python text with the same rows is sent instead.

The notice has no plan card and no buttons, and nothing is pending. Ask
"propose it" to see the card. Within 30 minutes, and if the forecast has not
changed, the card shows exactly the plan from the notice. Otherwise the plan is
recomputed and the bot says what changed. The card is a **draft**: the plan
record is created only when you press Approve. Approve checks the latest
forecast first and then queues the plan. The old plan's unstarted jobs are
withdrawn; started jobs always finish. Reject discards the draft and changes
nothing.

To try it, use **Simulated weather event** on the dashboard: pick a from and to
time (hours or days) and a solar percentage, for example 20% for two cloudy
days, and press Apply. The solar meter on the dashboard is read-only: it
always follows the forecast and the weather events (there is no manual
slider). New plans include the events (the approval card says so). After a
Reset the bot says which plans were closed and how many orders need a new
plan. Clear all (or Reset) removes the events. Order priorities are 1, 2, or 3
only.

```bash
curl -X POST http://127.0.0.1:5000/weather/events -H "Content-Type: application/json" -d "{\"start\":\"2026-12-15T08:00\",\"end\":\"2026-12-17T18:00\",\"percent\":20}"
curl http://127.0.0.1:5000/weather/events
curl -X DELETE http://127.0.0.1:5000/weather/events
curl "http://127.0.0.1:5000/changes?since=0"
```

The bot keeps the last 40 messages of each manager's chat in the database, plus
the latest 5 automatic alerts, so follow-up questions work. A chat idle for 12
hours starts fresh; `/new` clears it at once. Every message also gets the current
state from the database: the factory time, open and recently finished orders, and
whether the latest plan card was approved or rejected.

Only one copy of the bot may run per token. With two, each gets part of the
messages and has its own orders, so the bot seems to forget. It warns the manager
in the chat when that happens.

## Approval boundary check

```bash
curl -i -X POST http://127.0.0.1:5000/schedule -H "Content-Type: application/json" -d "{\"approval_id\":\"missing\",\"plan\":{\"plan_id\":\"PLAN-x\",\"jobs\":[]}}"
```

Expected: `HTTP/1.1 403`. Approvals need `MANAGER_KEY`, are tied to one plan,
and work once (a replay returns 409).

## Tests

Plain Python scripts, no pytest and no API key needed (only `test_solar.py`
uses the internet). Each prints one `PASS` line per check.

```bash
python src/test_scheduler.py
python src/test_controller.py
python src/test_database.py
python src/test_agent.py
python src/test_telegram.py
python src/test_memory.py
python src/test_cli.py
python src/test_solar.py
python src/test_forecast.py
python src/test_features.py
```

Other commands: `python src/agent.py "Plan all active orders."` (one live agent
run); `python src/fetch_weather.py` (stores 30 days of hourly weather in
`data/weather_30d.csv`).

## File map

| Path | Purpose |
|---|---|
| `src/controller.py` | Simulated factory HTTP server; enforces approvals |
| `src/scheduler.py` | Deterministic planner (greedy + OR-Tools CP-SAT) and baseline |
| `src/agent.py` | LLM agent and its tools |
| `src/forecast_watch.py` | Solar forecast decreases: detection, three-row comparison, drafts |
| `src/approval.py` | Approval flow shared by the bot and the terminal chat |
| `src/telegram_bot.py` | Telegram UI for the manager |
| `src/cli.py` | One-command terminal demo with yes/no approval |
| `src/database.py`, `src/seed.py` | SQLite orders, plans, events; demo seeding |
| `src/solar.py`, `src/fetch_weather.py` | Open-Meteo forecast → PV power; 30-day weather file |
| `src/reports.py` | PDF reports (plan and monthly), Arabic or English, Tajawal font in `data/fonts/` (needs `uharfbuzz`) |
| `src/texts.py` | Manager-facing wording in Arabic and English, 12-hour times, rejection reasons |
| `src/notices.py` | Automatic messages: order done, order at risk, morning summary, dashboard machine stops |
| `src/static/factory3d-daily/` | The 3D dashboard page. Opened on its own it runs on sample data |
| `src/static/factory3d/` | The same page in its version for the demo video; not served at `/dashboard` |
| `src/static/factory3d-live/data.js` | Connects the 3D page to the running factory; served at `/dashboard` |
| `src/static/dashboard.html` | The earlier dashboard, at `/dashboard/classic` (works without 3D) |
| `data/` | Factory, tariff, 20 sample orders, 30-day weather |

## Troubleshooting

| Symptom | Fix |
|---|---|
| PowerShell: running `venv\Scripts\activate` is blocked | Run `Set-ExecutionPolicy -Scope Process Bypass` once in that window, then activate again |
| `ModuleNotFoundError: flask` | Activate the venv, then `pip install -r requirements.txt` |
| Port 5000 already in use | Stop the old server, or use `--port 5001` and update `FACTORY_URL` |
| `ANTHROPIC_API_KEY is missing` | Fill in `.env` and save the file |
| Bot: `Missing TELEGRAM_BOT_TOKEN` / `Missing MANAGER_KEY` | Same; both are required for the bot |
| Approve fails with 503 | The controller was started without `MANAGER_KEY`; restart it after saving `.env` |
| Approve fails with 403 | The bot and controller have different `MANAGER_KEY` values |
| Approve fails with 400 "starts in the past" | The controller clock moved after the plan was made; ask for a new plan |
| All orders look late | Seed date and controller clock differ; rerun the seed and reset commands |
| Dashboard solar is zero | `POST /solar/sync`; check internet. Without a forecast the system uses zero solar and says so |
| `UnicodeEncodeError` on Windows | PowerShell: `$env:PYTHONIOENCODING="utf-8"` |
| After **Reset** on the dashboard, plans look lost | Expected: the controller forgets its queue. On the next message or check the bot closes those plans and makes their orders active again, so you can plan anew |
| No internet during the demo | The last forecast is cached in `data/`; the plan card warns about any date with no forecast |
