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
| `CHANGE_POLL_SECONDS` | Optional: seconds between checks for dashboard changes (default 30, `0` = off) |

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
the order changes only after the manager approves; started jobs still finish. With `MANAGER_USER_ID` set, the bot re-checks
approved plans on its own every `MONITOR_MINUTES` (real minutes, not simulated
time). Each check compares the latest forecast and the factory's solar meter for
the current simulated hour: a meter at least 30% and 5 kW below or above the
forecast counts as a significant change. A change of at least 10% of the
plan's solar (and 5 kWh), or 0.5 JOD in cost, also counts.

To try it, use **Simulated weather event** on the dashboard: pick a from and to
time (hours or days) and a solar percentage, for example 20% for two cloudy
days or 150% for clear skies, and press Apply. The agent treats the event like
a forecast update: new plans include it (the approval card says so), the check
of approved plans uses it, and the solar meter follows it. The bot reacts
within `CHANGE_POLL_SECONDS` (30 s) without calling the AI model: it re-checks
every approved plan and either proposes a replacement for approval or says
the conditions changed but the plan stays, and why. After a Reset it says
which plans were closed and how many orders need a new plan. A plan proposed
before a weather change can no longer be approved, and a new proposal
withdraws an older one for the same work.

SolarFlow puts solar first: a replacement is offered if it is cheaper without
more grid, or if it draws at least 1 kWh less from the grid for at most 5%
more cost (at most 1 JOD), never with more late orders. Clear all (or Reset)
removes the events. The solar slider still sets
a one-hour manual meter value; it stays until the dashboard is reloaded or
reset.

```bash
curl -X POST http://127.0.0.1:5000/weather/events -H "Content-Type: application/json" -d "{\"start\":\"2026-12-15T08:00\",\"end\":\"2026-12-17T18:00\",\"percent\":20}"
curl http://127.0.0.1:5000/weather/events
curl -X DELETE http://127.0.0.1:5000/weather/events
curl "http://127.0.0.1:5000/changes?since=0"
```

The bot keeps the last 20 messages of each manager's chat in the database
(automatic alerts included), so follow-up questions work. A chat idle for two
hours starts fresh; `/new` clears it at once.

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
python src/test_cli.py
python src/test_solar.py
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
| `src/approval.py` | Approval flow shared by the bot and the terminal chat |
| `src/telegram_bot.py` | Telegram UI for the manager |
| `src/cli.py` | One-command terminal demo with yes/no approval |
| `src/database.py`, `src/seed.py` | SQLite orders, plans, events; demo seeding |
| `src/solar.py`, `src/fetch_weather.py` | Open-Meteo forecast → PV power; 30-day weather file |
| `src/reports.py` | PDF reports (plan and monthly) |
| `src/static/dashboard.html` | Read-only factory dashboard |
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
