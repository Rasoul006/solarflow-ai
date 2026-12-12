# SolarFlow AI

An energy-aware production planner for a small factory. A manager writes to a
Telegram bot in plain language. A real LLM agent reads orders, the factory
setup, and a **real solar forecast**, then a pure-Python scheduler builds a plan
that uses solar power first and cheap tariff hours second, while meeting every
deadline. Nothing runs until the manager presses **Approve**; the factory
controller enforces that rule.

RoboCraft 2.0.0 · Green Economy & Energy track.

> **Simulation notice.** The factory, machines, and orders are synthetic. The
> solar forecast (Open-Meteo), the electricity tariff (EMRC, Jordan), and the
> CO₂ emission factor (Jordan Ministry of Environment) are real published data.
> Every cost, energy, and CO₂ figure the system shows is a **simulation
> output**, not a measured saving.

---

## Quick start: one command, no Telegram (recommended for judges)

You need Python 3.10+, internet, and an **Anthropic API key**. Nothing else:
no Telegram token, and no other setup.

```bash
git clone https://github.com/Rasoul006/solarflow-ai.git
cd solarflow-ai
python -m venv venv
# Windows:      venv\Scripts\activate
# macOS/Linux:  source venv/bin/activate
pip install -r requirements.txt
```

Create a file named `.env` in the project folder with one line:

```text
ANTHROPIC_API_KEY=your-key-here
```

Run:

```bash
python src/cli.py
```

This one command starts the simulated factory, loads the 8 sample orders,
sets the simulated clock to the real current hour (the orders' deadlines
move to the coming days), fetches the real solar forecast,
and opens a chat. It also prints the dashboard address
(<http://127.0.0.1:5000/dashboard>) to watch the factory in a browser.

**Sample case: try this first.**

1. Type `Plan all active orders`. The agent reads the orders, the clock, and
   the forecast, runs the scheduler, and shows a plan card with solar kWh,
   grid kWh, cost, CO₂, and deadlines.
2. The chat stops and asks `Approve plan PLAN-…? (yes/no)`. This is the
   **human approval point**: nothing runs until you type `yes`.
3. Type `yes`. The controller queues the jobs.
4. Type `/tick 4` to advance the simulated clock. Machines start, the meter
   moves, and finished jobs appear (`/schedule`, `/history`, or the dashboard).

**More inputs to try** (English or Arabic):
`What orders are active?` ·
`Add order ORD-20: 300 units by tomorrow 16:00, priority 2` ·
`ORD-3 should be 1200 units` · `Cancel ORD-6` ·
`Run the baseline plan for comparison` · `خطط كل الطلبيات` ·
an off-topic question (it politely declines).

**An order that cannot meet its deadline** (shows the alternatives step):
`Add order ORD-RUSH: 4000 units by tomorrow 10:00, priority 1`. The agent
re-plans everything, finds the order impossible, compares alternatives
(deliver it late while every other order stays on time, or put it first and
let lower-priority orders slip), recommends one, and asks you to approve.
Then try `Propose the priority first option instead`.

After approving a plan: `Does the approved plan still hold with the latest
weather forecast?` (re-checks it against a fresh forecast) and
`Give me the monthly report` (writes `reports/monthly-2026-12.csv`). Answer `no` to see a plan
rejected with nothing started. Type `/help` for all commands, `/quit` to stop.

Each run starts from a fresh demo database (`data/demo.db`); add `--keep` to
continue from the last run, or `--port 5001` if port 5000 is busy.

---

## What it does

1. The manager asks the bot: *"Plan all active orders."*
2. The agent (Claude, via the Anthropic API) calls real tools: list orders,
   read the controller clock and factory config, fetch the Open-Meteo
   forecast, run the scheduler.
3. The scheduler places every job inside work hours (06:00–20:00), never
   overlaps a machine, meets deadlines, and picks the hours with the lowest
   grid cost per unit produced.
4. Each order is classified: **A** on time on solar alone, **B** on time
   but needs grid power, **C** late or cannot meet its deadline. If an order
   cannot meet its deadline, the agent compares alternative plans and
   recommends the best one.
5. The bot shows a plan card (with a warning if the real forecast was
   unavailable for a date, which then counts as zero solar), including the
   savings against the baseline for the same orders: solar kWh, grid kWh, cost (JOD), CO₂ (kg), and
   on-time/late counts. All numbers are computed by Python.
6. The manager presses **Approve**. Only then does the bot create an approval
   and send the exact plan to the controller, which queues the jobs.
7. The simulated factory runs the queue; the dashboard shows machines, the
   meter, and finished jobs.

Example result for the 8 sample orders on 16 December 2026 (simulation, real
forecast fetched on 9 December 2026):

| Strategy | Solar kWh | Grid kWh | Cost (JOD) | CO₂ (kg) | On time |
|---|---:|---:|---:|---:|---:|
| Baseline (start as early as possible) | 241.12 | 805.88 | 52.400 | 369.49 | 8 / 8 |
| **SolarFlow** | **707.33** | **326.67** | **20.956** | **149.77** | 8 / 8 |

Forecast-dependent: rerun on the demo day for current numbers.

---

## Requirements

- Python 3.10 or newer
- Internet access (Open-Meteo forecast, Anthropic API, Telegram)
- An Anthropic API key
- For the Telegram bot only: a bot token from [@BotFather](https://t.me/BotFather)

## Setup

macOS / Linux:

```bash
git clone https://github.com/Rasoul006/solarflow-ai.git
cd solarflow-ai
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Windows (PowerShell):

```powershell
git clone https://github.com/Rasoul006/solarflow-ai.git
cd solarflow-ai
python -m venv venv
venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env
```

Fill in `.env` (it is git-ignored; never commit it):

| Variable | What it is |
|---|---|
| `ANTHROPIC_API_KEY` | Your Anthropic API key |
| `ANTHROPIC_MODEL` | A model available to your key, e.g. `claude-sonnet-5-5` |
| `TELEGRAM_BOT_TOKEN` | Your bot token from BotFather |
| `FACTORY_URL` | Controller address, normally `http://127.0.0.1:5000` |
| `MANAGER_KEY` | Shared secret between the bot and the controller (see below) |
| `MANAGER_USER_ID` | Optional: your numeric Telegram user ID; only you can approve |

Generate `MANAGER_KEY` once:

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

The agent never reads `MANAGER_KEY`.

---

## Run the full demo with the Telegram bot

The quick start above needs no Telegram. This section runs the same system
with the Telegram bot as the manager's interface.

Run every command from the project root with the virtual environment active.
Use three terminals.

**Terminal 1 — factory controller** (keeps its state in memory; do not restart
it mid-demo):

```bash
flask --app src/controller run
```

Open the dashboard: <http://127.0.0.1:5000/dashboard>

**Terminal 2 — seed orders** (the controller's clock already starts at the
real current hour; the sample deadlines shift by whole days to the coming
days; re-running never duplicates):

```bash
python src/seed.py --start now
curl -X POST http://127.0.0.1:5000/solar/sync
```

To use a fixed date instead (for a repeatable recording), pass the same time
to both: `python src/seed.py --start 2026-12-16T08:00` and
`curl -X POST http://127.0.0.1:5000/reset -H "Content-Type: application/json" -d "{\"clock\":\"2026-12-16T08:00\"}"`.
The terminal demo takes `python src/cli.py --start 2026-12-16T08:00`.

The dashboard's **Go to date and time** moves the simulated clock forward
(machines produce through every hour); **Reset** returns to the start.

**Terminal 3 — Telegram bot:**

```bash
python src/telegram_bot.py
```

Then in Telegram:

1. Send `/start`.
2. Send `Plan all active orders`. The agent replies and a plan card with
   **Approve** / **Reject** buttons follows.
3. Press **Approve**. The bot confirms what the controller queued.
4. Advance time and watch the jobs run, from the dashboard or with:

   ```bash
   curl -X POST http://127.0.0.1:5000/tick -H "Content-Type: application/json" -d "{\"hours\":3}"
   curl http://127.0.0.1:5000/schedule
   curl http://127.0.0.1:5000/history
   ```

5. Compare with the baseline: send `Run the baseline plan for comparison`.

Other things to try: `What orders are active?`,
`Add order ORD-20: 300 units by tomorrow 16:00, priority 2`,
`ORD-3 should be 1200 units`, `Cancel ORD-6`. Only orders that are not yet
queued can be changed; a plan made before a change can no longer be approved.
The bot answers only questions about the factory, energy, and plans; it
politely declines unrelated requests.

### The approval boundary (security check)

Try to queue a plan without a manager approval:

```bash
curl -i -X POST http://127.0.0.1:5000/schedule -H "Content-Type: application/json" -d "{\"approval_id\":\"missing\",\"plan\":{\"plan_id\":\"PLAN-x\",\"jobs\":[]}}"
```

Expected: `HTTP/1.1 403`. The agent's tools are read, plan, and propose only;
it has no tool that approves, schedules, or starts a machine. Approvals need
`MANAGER_KEY`, are tied to one plan, and work once (a replay returns 409).

---

## Tests

Plain Python scripts (no pytest needed). None of them need an API key; only
`test_solar.py` uses the internet.

```bash
python src/test_scheduler.py
python src/test_controller.py
python src/test_database.py
python src/test_agent.py
python src/test_telegram.py
python src/test_cli.py
python src/test_solar.py
```

Each prints one `PASS` line per check and stops at the first failure.

To try the live agent once from the terminal:

```bash
python src/agent.py "Plan all active orders."
```

---

## How it is built

```text
Manager (Telegram)
   │
telegram_bot.py ──► agent.py (Anthropic tool calling)
   │                  ├─ controller: GET /config, /clock, /schedule
   │                  ├─ solar.py ──► Open-Meteo (real HTTP)
   │                  ├─ database.py (SQLite)
   │                  └─ scheduler.py (pure Python)
   │
   │  Approve pressed
   ├─ POST /approve/<id>   (X-Manager-Key)
   └─ POST /schedule       (approval + exact plan)
          │
controller.py (simulated factory: queue, clock, meter) ──► dashboard.html
```

| Path | Purpose |
|---|---|
| `src/controller.py` | Simulated factory HTTP server; enforces approvals |
| `src/scheduler.py` | Deterministic planner and baseline |
| `src/agent.py` | LLM agent and its tools |
| `src/cli.py` | One-command terminal demo with yes/no approval (no Telegram) |
| `src/telegram_bot.py` | Telegram UI for the manager |
| `src/approval.py` | Approval flow shared by the bot and the terminal chat |
| `src/database.py`, `src/seed.py` | SQLite orders, plans, events; demo seeding |
| `src/solar.py` | Open-Meteo forecast → PV power, with cache and fallback |
| `src/static/dashboard.html` | Read-only factory dashboard |
| `data/` | Factory, tariff, and sample orders |
| `docs/` | Technical description and data source statement |

The LLM never does arithmetic: all energy, cost, and CO₂ numbers come from
Python, and the plan the manager approves is the one the scheduler computed,
stored unchanged.

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| `ModuleNotFoundError: flask` | Activate the venv, then `pip install -r requirements.txt` |
| Port 5000 already in use | Stop the old server, or run with `--port 5001` and update `FACTORY_URL` |
| `ANTHROPIC_API_KEY is missing` | Fill in `.env` and save the file |
| Bot: `Missing TELEGRAM_BOT_TOKEN` / `Missing MANAGER_KEY` | Same; both are required |
| Plan card shows the plan, but Approve fails with 503 | The controller was started without `MANAGER_KEY`; restart it after saving `.env` |
| Approve fails with 403 | The bot and controller have different `MANAGER_KEY` values |
| Approve fails with 400 "starts in the past" | The controller clock moved after the plan was made; ask for a new plan |
| All orders look late or infeasible | Seed date and controller clock differ; rerun the seed and reset commands |
| Dashboard solar is zero | Call `POST /solar/sync`; check internet. Without a forecast the system uses zero solar and says so |
| Windows console shows `UnicodeEncodeError` | `set PYTHONIOENCODING=utf-8` (PowerShell: `$env:PYTHONIOENCODING="utf-8"`) |

## Data sources

See [docs/DATA_SOURCES.md](docs/DATA_SOURCES.md). In short: Open-Meteo solar
forecast for Irbid, EMRC medium-industry time-of-use tariff (July 2024), and
0.4585 kg CO₂/kWh for Jordan's grid. The factory and orders are synthetic.
