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
the current simulated hour: a meter at least 30% and 5 kW below the forecast
counts as a significant change. To try it, move the clock to daylight on the
dashboard, then lower the solar slider (it stays a manual value until the
dashboard is reloaded or reset).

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
| No internet during the demo | The last forecast is cached in `data/`; the plan card warns about any date with no forecast |
