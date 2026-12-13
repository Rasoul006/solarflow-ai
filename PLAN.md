# SolarFlow AI — Living Project Plan

> **Read this first.** This file is the single source of truth for the project:
> where we are, what is finished, what is next, and who owns it.
>
> **Repository rule: anyone who edits this repo must update this plan and push
> the update with their change.** Code, data, docs, and demo scripts all count.
> A change is not finished until `PLAN.md` reflects it. See
> [Plan maintenance](#14-plan-maintenance-required-in-every-change).

| Field | Value |
|---|---|
| Project | SolarFlow AI |
| Competition | RoboCraft 2.0.0 |
| Track | Green Economy & Energy |
| Team repo | <https://github.com/Rasoul006/solarflow-ai> |
| Local path | `~/solarflow-ai` |
| Snapshot date | **13 December 2026** |
| Code snapshot commit | **`947bff6`** (`main`, after the secret-history purge; code tree identical to the pre-purge `3d9d4c2`) |
| Submission target | **14 December 2026** (do not wait for the hard deadline) |
| Hard deadline | **15 December 2026** |
| Current phase | `task/match-proposal` (744 checks) makes the prototype match the Phase 1 proposal PDF item by item: OR-Tools CP-SAT scheduler, four alternatives incl. two-machine split and extended shift, automatic monitoring with replacement plans, PDF reports, controller command log, both tariff classes, 20 orders in weekly batches, 30-day weather data. Code complete on `main` (442 checks), including every Phase 1 proposal step and a one-command judge demo (`python src/cli.py`). Live-key smoke test and a live end-to-end run passed on 9 Dec. README, data statement, and technical description written. Telegram token rotated; on 13 Dec `.env` was purged from every commit and all branches force-pushed, and the leaked @SolarFlowAI_Bot token was revoked (getMe now returns Unauthorized). Left: phone test of the bot, check data citations, video, fresh-clone test. |

---

## Contents

1. [What we are building](#1-what-we-are-building)
2. [Competition requirements](#2-competition-requirements)
3. [Current status](#3-current-status)
4. [Repository map and ownership](#4-repository-map-and-ownership)
5. [How to run the project](#5-how-to-run-the-project)
6. [Architecture](#6-architecture)
7. [Shared contracts](#7-shared-contracts-do-not-break)
8. [Workstreams](#8-workstreams)
9. [Integration and merge plan](#9-integration-and-merge-plan)
10. [Definition of done](#10-definition-of-done)
11. [Risks and open decisions](#11-risks-and-open-decisions)
12. [Team rules](#12-team-rules)
13. [Demo script](#13-demo-script)
14. [Plan maintenance](#14-plan-maintenance-required-in-every-change)
15. [Changelog](#15-changelog)

---

## 1. What we are building

SolarFlow AI is a prototype factory energy manager. It schedules production
orders so that machines use solar electricity first, then grid electricity. It
reports the cost and CO₂ saved compared with a simple "start as early as
possible" baseline. A human manager must approve a plan before any machine
starts.

The demo factory is **simulated**. The solar forecast, tariff, and emission
factor are **real published data**. The orders and machines are **synthetic**.
Every result shown to judges must be labelled as a simulation.

### The problem

A small factory pays time-of-use electricity prices and produces CO₂ from grid
electricity. It has a solar array, but production is usually scheduled without
looking at the sun or the tariff. Solar power is wasted at midday, and heavy
loads run during expensive or dirty hours.

### The solution

1. The manager talks to a Telegram bot in plain language.
2. A real LLM agent turns the request into tool calls. The tools read orders,
   factory configuration, the simulated clock, and the real solar forecast.
3. A pure-Python scheduler builds a plan that respects machine capacity, work
   hours, and deadlines, and prefers solar and cheap hours.
4. The manager sees the plan with its cost, CO₂, and deadline status.
5. Only after the manager presses **Approve** does the bot ask the controller
   to queue the jobs.
6. The factory simulator executes the queue and the dashboard shows the result.

### What is real and what is simulated

| Thing | Status | Source |
|---|---|---|
| Solar forecast for Irbid | **Real** | Open-Meteo hourly shortwave radiation, converted to kW |
| Electricity tariff | **Real published tariff** | EMRC medium-industry time-of-use tariff, July 2024 |
| CO₂ emission factor | **Real published factor** | Jordan Ministry of Environment, 0.4585 kg CO₂/kWh |
| Factory, machines, orders | **Simulated** | `data/factory.json`, `data/orders.json` |
| Machine execution and meter | **Simulated** | `src/controller.py` |
| Cost/CO₂/impact numbers | **Calculated simulation** | Python, using the data above |

### Non-goals (do not build these)

- A connection to a real factory or real machines.
- Replanning without a new manager approval (a replacement plan is only
  proposed; it replaces unstarted jobs after Approve).
- A distributed system. (OR-Tools CP-SAT is used inside the scheduler since
  12 Dec, to match the proposal.)
- Public hosting, Docker, Kubernetes, or a cloud deployment.
- Pause/resume, user accounts, or multi-factory support.

Cutting these is deliberate. The guide rewards a small system that really runs.

---

## 2. Competition requirements

These are mandatory. A missing item can disqualify the submission.

| # | Deliverable | Owner | Status |
|---|---|---|---|
| 1 | Working prototype, runnable on a laptop | Everyone | Done: fresh clone + `python src/cli.py` runs end to end (13 Dec) |
| 2 | Source code in the GitHub repository | Everyone | Done; give judges access before submission |
| 3 | `README.md` with setup, keys, run, and demo steps | Member C | Done: ~100 lines (requirements, run, sample case, sample inputs); details in `docs/RUNNING.md`. A teammate who did not build it should follow it once |
| 4 | Two-page technical description | Member D | Done: `docs/TECHNICAL_DESCRIPTION.md` (~880 words; tools, LLM choice, approval point, done/not done, monthly cost) |
| 5 | Data source statement | Member A | Done: `docs/DATA_SOURCES.md` names the official category of each source (re-check tariff and emission citations) |
| 6 | Screen recording, **10 minutes maximum** | Member D (lead), Member B (security clip) | Not started |

### Non-negotiable rules

- Use real tools and real HTTP calls. No fixed or fake tool results in the
  running product.
- Python does all arithmetic. The LLM may choose tools and copy numbers from
  tool results; it must never calculate cost, energy, or CO₂ itself.
- Human approval must be **implemented and enforced**, not only described.
- No API keys, tokens, or personal data in code, commits, screenshots, or
  videos. Keys live only in `.env`, which is git-ignored.
- Do not change the problem or the track.
- Label every result as a simulation. Never claim measured factory savings.
- Test doubles are allowed **inside tests only**. They must never be a runtime
  fallback. The current fake reply in `telegram_bot.py` must be deleted.

---

## 3. Current status

Verified locally on 8 December 2026 by running the test scripts.

| Area | Status | Evidence / notes |
|---|---|---|
| Real solar forecast | **Done** | `src/solar.py`: Open-Meteo call, W/m² → kW, 3-hour cache, zero-output fallback |
| Solar tests | **Done** | `./venv/bin/python src/test_solar.py` → 10 checks pass |
| Controller, base routes | **Done** | `GET /config`, `/machines`, `/meter`, `/clock`, `/approvals`, `/history`, `/dashboard` |
| Controller tests | **Done** | `src/test_controller.py` → 59 checks on `main`, 69 on `task/integration-fixes` (bad clock values → 400, empty plan → 400, constant-time key check) |
| Dashboard solar sync | **Done** | Auto-calls `POST /solar/sync` on load, clock jump, and reset; manual slider pauses sync until reset |
| Batch scheduling and queue | **Done** | `POST /schedule` validates the whole plan atomically; per-machine queue executes through `POST /tick`; `GET /schedule` shows it |
| Manager approval enforcement | **Done** | `X-Manager-Key`, plan-bound single-use approvals, replay → 409, atomic `/schedule` leaves the approval unused on failure |
| Scheduler / baseline | **Done (code + tests)** | `src/test_scheduler.py` → 82 checks on `task/integration-fixes`: lowest-grid-cost-per-unit score and `busy` queue hours; data statement and impact write-up still pending |
| Database | **Done (code + tests)** | `src/database.py`, `src/seed.py`, `src/test_database.py` → 53 checks on `task/integration-fixes` (adds `get_plan_record`); temp DB only |
| Real LLM agent | **Done; live smoke passed 9 Dec** | `src/test_agent.py` → 40 checks on `task/integration-fixes`, now passing on Windows too; `propose_plan` stores the scheduler's own plan, never numbers typed by the model; live smoke with `claude-haiku-5-5` passed: real tool calls, numbers copied exactly, asks for missing details, plan proposed and queued |
| Telegram bot | **Done (branch)** | `task/integration-fixes`: fake fallback deleted, real agent, approval card, `/approve` → `/schedule`, honest failure messages, double-click lock; `src/test_telegram.py` → 57 checks. Needs a rotated token for a live run |
| README | **Written (branch)** | Setup for macOS/Linux and Windows, `.env`, demo run, 403 check, tests, troubleshooting |
| Technical description / data statement | **Drafts (branch)** | `docs/TECHNICAL_DESCRIPTION.md`, `docs/DATA_SOURCES.md` |
| Video | **Not started** | Record on final `main` after the token is rotated |
| Proposal match (12 Dec) | **Done (branch `task/match-proposal`)** | OR-Tools CP-SAT scheduler, alternatives (two machines, priority first, extended shift, deliver late), monitoring + replacement plans, PDF reports, `GET /commands`, medium + large tariff, 20 orders in batches, 30-day weather CSV; 744 checks; live HTTP run and live LLM run passed. Needs `pip install -r requirements.txt` (adds `ortools`, `fpdf2`) |

### Known blockers

1. ~~**`ANTHROPIC_API_KEY` is still a placeholder.**~~ Resolved 9 December:
   the live key works and the live smoke test passed. Original note: The agent tool layer and the scripted no-key test are merged to
   `main`; the real LLM cannot run without a key. Do not fake it. Run the
   live-key smoke test as soon as a key exists. If there is no key by
   **9 December**, escalate to the team lead that day.
2. ~~**Telegram tokens in Git history.**~~ Resolved 13 December: `.env` was
   purged from every commit on every branch and all branches were force-pushed;
   the @SolarFlow_AI_bot token was rotated on 9 December, and the second leaked
   token (@SolarFlowAI_Bot) was revoked in BotFather on 13 December (verified
   dead: `getMe` returns Unauthorized). Keep tokens only in `.env`, which is
   git-ignored, and treat every previously exposed token as public.
3. **The sample orders end on 9 December, but the quick check is 16–17
   December.** Use `src/seed.py` and `POST /reset` to move the demo to the
   correct date. Do not hand-edit dates during the demo.
4. **End-to-end without the LLM passed on 9 December** (`task/integration-fixes`):
   a live controller over HTTP, 8 seeded orders for 2026-12-16, agent tools
   `run_scheduler` + `propose_plan`, bot `approve_plan` → `/approve` →
   `/schedule`, 25 jobs queued, a second plan queued around the first, and
   `/tick` ran every job to completion on time. Only the live LLM step is left.

### Starting order (7 December)

The live key test is deferred, not cancelled. Start in this order:

| Order | Member | First task | Needs live key? |
|---|---|---|---|
| 1 | A | Scheduler skeleton + first deterministic test | No |
| 2 | B | Failing 403 approval test | No |
| 3 | C | Database foundation + temp-DB tests | No |
| 4 | D | Agent tool layer + scripted no-key test | No |
| Later | D | Live-key smoke test | **Yes** |

**Status 8 December:** steps 1–3 are complete — the scheduler (72 checks),
batch controller (59 checks), and database (51 checks) are merged. D's agent
tool layer and 35-check no-key test are merged too. The live-key smoke test
runs the moment a key exists and must pass before the first end-to-end run.

### Smoke checks that must keep working

| Check | Expected |
|---|---|
| `GET /dashboard` | Dashboard loads and shows SolarFlow |
| `POST /solar/sync` at 08:00 | About `0.51` kW |
| `POST /solar/sync` at 13:00 | About `26.9` kW on 5 Dec, `29.1` kW on 6 Dec |
| `POST /machines/M1/start` without approval | HTTP 403 |
| `GET /meter` | `load_kw`, `solar_kw`, `grid_kw`; grid never negative |

---

## 4. Repository map and ownership

**Only edit files you own.** If you need a change in another file, ask its
owner. `PLAN.md` is the exception: everyone must update it.

| Path | What it is | Owner |
|---|---|---|
| `PLAN.md` | This plan | Everyone (required update) |
| `README.md` | Judge-facing setup and demo guide (short) | Member C |
| `docs/RUNNING.md` | Telegram setup, settings, tests, file map, troubleshooting | Member C |
| `requirements.txt` | Python dependencies | Member D |
| `.env.example` | Key template, no real values | Member D |
| `data/factory.json` | Machines, work hours, PV settings | Frozen |
| `data/orders.json` | Synthetic sample orders | Member C (seed only) |
| `data/tariff.json` | Tariff periods and emission factor | Frozen |
| `data/solar_curve.json` | Runtime forecast cache, untracked — do not commit | Generated |
| `data/solarflow.db` | Runtime SQLite DB, git-ignored | Generated |
| `src/solar.py` | Real Open-Meteo forecast and cache | **Done — frozen** |
| `src/test_solar.py` | Solar tests | **Done — frozen** |
| `src/solar_bridge.py` | Optional CLI forecast → meter bridge | **Done — optional** |
| `src/controller.py` | Fake factory HTTP server | **Member B** |
| `src/test_controller.py` | Controller tests | **Member B** |
| `src/scheduler.py` | Pure-Python planner and baseline | **Member A** |
| `src/test_scheduler.py` | Scheduler tests | **Member A** |
| `src/database.py` | SQLite orders, plans, events | **Member C** |
| `src/seed.py` | Shift sample orders to demo date and seed DB | **Member C** |
| `src/test_database.py` | Database tests, temporary DB | **Member C** |
| `src/agent.py` | Real LLM agent and tools | **Member D** |
| `src/test_agent.py` | Agent tests, no live API needed | **Member D** |
| `src/telegram_bot.py` | Telegram UI and approval flow | **Member C** |
| `src/test_telegram.py` | Approval-flow test, no live LLM needed | **Member C** |
| `src/static/dashboard.html` | Factory dashboard | **Done — frozen** |
| `src/weather_test.py` | One-off exploration script | Scratch; not part of the product |
| `reports/` | Generated CSV/report output, git-ignored | Generated |

`src/weather_test.py` and `src/solar_bridge.py` are optional. Do not spend
demo time on them.

---

## 5. How to run the project

### 5.1 First-time setup

```bash
cd ~/solarflow-ai
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Fill in .env with your own keys. Never commit it.
```

Create `.env` with these names (values are never committed):

```text
ANTHROPIC_API_KEY=
TELEGRAM_BOT_TOKEN=
FACTORY_URL=http://127.0.0.1:5000
MANAGER_KEY=
MANAGER_USER_ID=
ANTHROPIC_MODEL=
```

`MANAGER_KEY` is a shared secret between the controller and the bot. Generate
one with:

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

The agent process must never read or receive `MANAGER_KEY`.

### 5.2 Start the controller

```bash
cd ~/solarflow-ai
./venv/bin/flask --app src/controller run
```

Open <http://127.0.0.1:5000/dashboard>.

The controller keeps its state in memory. **Restarting it resets the clock,
machines, approvals, queue, and solar meter.** Do not restart it during the
demo.

### 5.3 Run the tests

The project uses plain Python test scripts, not pytest (pytest is not
installed).

**Windows:** use `venv\Scripts\python.exe` instead of `./venv/bin/python`, and
`venv\Scripts\flask.exe` instead of `./venv/bin/flask`. Set
`PYTHONIOENCODING=utf-8` if the console cannot print emoji.

```bash
cd ~/solarflow-ai
./venv/bin/python src/test_solar.py
./venv/bin/python src/test_controller.py
./venv/bin/python src/test_scheduler.py
./venv/bin/python src/test_database.py
./venv/bin/python src/test_agent.py
./venv/bin/python src/test_telegram.py
```

`test_solar.py` makes a live Open-Meteo request. It needs internet for the
first check. If Open-Meteo is down, the module must use its cache or its
zero-output fallback; the product must not crash.

### 5.4 Reset the demo state

`POST /reset` accepts an optional clock body:

```bash
curl -s -X POST http://127.0.0.1:5000/reset \
  -H "Content-Type: application/json" \
  -d '{"clock":"2026-12-16T08:00"}'
curl -s -X POST http://127.0.0.1:5000/solar/sync
```

### 5.5 Common problems

| Symptom | Cause / fix |
|---|---|
| `ModuleNotFoundError: flask` | Activate the venv or install requirements |
| Port 5000 already in use | Stop the old server: `lsof -ti :5000 \| xargs kill` |
| Dashboard solar is zero | Call `/solar/sync`; check internet; check the cache file |
| Orders all look late | The controller clock and the seeded deadlines are on different dates |
| `Missing TELEGRAM_BOT_TOKEN` | `.env` is missing or not loaded |
| Agent returns JSON text | Pull `main`; the real agent was merged at `0dd75f4` |
| `403` when starting a machine | No approval, wrong manager key, or the approval was already used |
| `503` on approve/schedule | `MANAGER_KEY` is missing from `.env` and the controller's environment |

---

## 6. Architecture

```text
Manager (Telegram)
      │  plain-language message
      ▼
telegram_bot.py ── ask_agent() ──► agent.py (real Anthropic tool calling)
      │                              │
      │                              ├── controller GET /config, /clock, /meter
      │                              ├── solar.py ──► Open-Meteo (real HTTP)
      │                              ├── database.py ──► SQLite
      │                              └── scheduler.py (pure Python)
      │
      │  reply + pending_plan_id
      ▼
Manager sees plan card: orders, machines, solar/grid kWh, cost, CO₂, deadlines
      │
      │  presses Approve
      ▼
telegram_bot.py
      ├── POST /approve/<approval_id>  (X-Manager-Key + plan_id)
      ├── POST /schedule              (approval_id + exact plan)
      └── database.set_plan_status()
      │
      ▼
controller.py (fake factory)
      ├── validates the whole plan
      ├── queues jobs per machine
      └── POST /tick executes the queue
      │
      ▼
dashboard.html (read-only view of clock, machines, meter, history)
```

### The approval boundary

The agent may **propose** a plan. It may not approve it. The approval ID is
created by the bot only after the manager clicks **Approve**, and the manager
key is known only to the bot and the controller. This is the safety story the
judges will test.

```text
Agent tools:     list orders, add order, read config/clock/solar,
                 run scheduler, propose plan, create report
Agent cannot:    approve, schedule, start a machine, read MANAGER_KEY

Bot can:         create approval ID, call /approve, call /schedule
Controller can:  reject a request with 403/409 and change nothing
```

---

## 7. Shared contracts (do not break)

Everyone codes against these. If a contract must change, update this section
first, tell the team, and update all callers in the same integration window.

### 7.1 Plan JSON

The scheduler produces this. The agent adds `plan_id` when it proposes the
plan. The bot sends the exact object to the controller.

```json
{
  "plan_id": "PLAN-abc12345",
  "jobs": [
    {
      "machine_id": "M1",
      "order_id": "ORD-1",
      "units": 200,
      "start_at": "2026-12-07T10:00",
      "end_at": "2026-12-07T14:00"
    }
  ],
  "orders": [
    {
      "id": "ORD-1",
      "units": 400,
      "deadline": "2026-12-08T18:00",
      "finish_at": "2026-12-07T14:00",
      "status": "on_time",
      "solar_kwh": 12.5,
      "grid_kwh": 27.5,
      "cost_jod": 1.62,
      "co2_kg": 12.61
    }
  ],
  "totals": {
    "solar_kwh": 0,
    "grid_kwh": 0,
    "cost_jod": 0,
    "co2_kg": 0,
    "on_time": 0,
    "late": 0
  },
  "infeasible": [],
  "assumptions": []
}
```

Rules:

- `plan_id` is `PLAN-` plus 8 lowercase hex characters, generated by the agent.
- All datetimes are naive local time in `Asia/Amman`, formatted
  `YYYY-MM-DDTHH:MM`, on the hour.
- `end_at` is **exclusive**: a job from 10:00 to 14:00 occupies four hourly
  slots (10, 11, 12, 13).
- `units` are positive integers. A job's duration is
  `ceil(units / units_per_hour)` hours.
- An order may appear in several jobs, on one or more machines, across days.
  Every job must fit inside one workday.
- `orders[].status` is `"on_time"` or `"late"`. Impossible orders also go in
  `infeasible` as `{"order_id": "...", "reason": "...", "earliest_finish": "..."}`.
- `assumptions` is a list of short strings, for example
  `"solar allocation is proportional to machine load in each hour"`.
- Compute with full precision; round only for display. Use 2 decimals for kWh,
  3 for JOD, 2 for kg CO₂.
- The controller only requires `plan_id` and `jobs`. The extra fields are for
  the manager and the report.

### 7.2 Agent return value

```python
{
    "reply": "Short message for the manager",
    "pending_plan_id": "PLAN-abc12345"   # or None
}
```

The old `needs_approval` / `approval_data` shape is **deprecated**. Remove it
from the bot when the new agent lands. The agent never returns an approval ID.

### 7.3 Controller HTTP API

Current routes are implemented. "Target" means the owner must add or change it.

| Method | Path | Status | Purpose |
|---|---|---|---|
| GET | `/config` | Done | Factory, machines, work hours, solar settings |
| GET | `/machines` | Done | Live machine state |
| GET | `/meter` | Done | Load, solar, grid in kW |
| GET | `/clock` | Done | Simulated time |
| GET | `/approvals` | Done | Recent approvals (debug) |
| GET | `/history` | Done | Recently finished jobs |
| GET | `/dashboard` | Done | Dashboard HTML |
| POST | `/clock` | Done | Set simulated clock; manual use only |
| POST | `/solar` | Done | Set solar meter; manual use only |
| POST | `/solar/sync` | Done | Set meter from real forecast |
| POST | `/reset` | **Done** | Reset; optional body `{"clock":"2026-12-16T08:00"}` |
| POST | `/approve/<approval_id>` | **Done** | Require `X-Manager-Key`, body `{"plan_id":"PLAN-..."}` |
| POST | `/schedule` | **Done** | Validate whole plan, then queue it |
| GET | `/schedule` | **Done** | Show loaded queues |
| POST | `/tick` | Done | Advance N hours and execute production |
| POST | `/machines/<id>/start` | Legacy | Single-job manual path; keep the same approval rules |

All errors return JSON `{"error": "..."}` with one of:

| Code | Meaning |
|---|---|
| 400 | Bad input, invalid job, overlap, past time, outside work hours, plan mismatch |
| 403 | Missing/wrong manager key, missing/unused approval |
| 404 | Unknown machine, order, or plan |
| 409 | Busy machine, replayed/used approval, duplicate order |
| 503 | Controller is missing `MANAGER_KEY` and cannot enforce approval |

`POST /schedule` is **all-or-nothing**. Validate every job first. If one job
is bad, change nothing: no queue entry, no approval consumption, no state
mutation.

### 7.4 Approval contract

```text
1. Agent proposes plan; DB status = "pending_approval".
2. Bot shows the plan card. No approval ID exists yet.
3. Manager clicks Approve.
4. Bot creates approval_id = "APR-" + uuid4().hex[:12].
5. Bot calls POST /approve/<approval_id>
       header: X-Manager-Key: <MANAGER_KEY>
       body:   {"plan_id": "PLAN-..."}
6. Controller stores {plan_id, approved_at, used: false} and returns 200.
7. Bot calls POST /schedule
       body: {"approval_id": "...", "plan": <exact plan>}
8. Controller validates everything, marks the approval used, queues the jobs,
   and returns 200.
9. Bot updates DB status to "scheduled" and tells the manager exactly what
   happened.
```

Invariants:

- One approval is tied to exactly one `plan_id` and can be used once.
- A replayed approval returns 409.
- A plan with a different `plan_id` returns 400.
- The agent has no tool that can call `/approve`, `/schedule`, or
  `/machines/<id>/start`.
- If the controller is offline or rejects the plan, the bot says **nothing was
  started**. It must never say "Approved & Saved" or "Approved & Started"
  unless the controller confirmed it.

### 7.5 Database API

Member C owns this. Use a temporary DB in tests via the `SOLARFLOW_DB`
environment variable; never test against `data/solarflow.db`.

```python
init_db()
save_order(order_id, units, deadline, priority)   # insert only; duplicate raises ValueError
get_order(order_id)                               # dict or None
get_active_orders()                               # list of dicts, status == "active"
update_order_status(order_id, status)             # explicit update
create_plan(plan)                                 # inserts JSON, returns plan_id
get_plan(plan_id)                                 # dict or None
get_plan_record(plan_id)                          # {plan_id, status, approval_id, error, plan} or None
update_order(order_id, units=None, deadline=None, priority=None)  # active orders only; logs old/new
set_plan_status(plan_id, status, approval_id=None, error=None)
log_event(kind, detail)
```

Suggested schema:

```sql
orders(id TEXT PRIMARY KEY, units INTEGER NOT NULL, deadline TEXT NOT NULL,
       priority INTEGER NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL)
plans(id TEXT PRIMARY KEY, plan_json TEXT NOT NULL, status TEXT NOT NULL,
      approval_id TEXT, error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)
events(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL,
       detail TEXT NOT NULL, created_at TEXT NOT NULL)
```

Plan statuses: `pending_approval`, `approved`, `rejected`, `scheduled`,
`running`, `done`, `failed`. Order statuses: `active`, `planned`, `done`,
`cancelled`. Keep transitions explicit and log every change.

### 7.6 Scheduler API

```python
def build_plan(orders, factory, solar_by_date, tariff, now, strategy="solarflow", busy=None):
    ...
```

- `orders`: list of dicts from `get_active_orders()`.
- `factory`: dict from `GET /config`.
- `solar_by_date`: `{"2026-12-07": [{"time": "...", "solar_kw": 0.0}, ...]}`
- `tariff`: dict loaded from `data/tariff.json`.
- `now`: controller clock as a `datetime`.
- `strategy`: `"solarflow"` or `"baseline"`.
- `busy`: optional jobs already queued in the controller
  (`[{"machine_id", "start_at", "end_at"}, ...]`, from `GET /schedule`). Those
  machine-hours stay free, so a second plan never overlaps the first.

Scheduling rules:

- Work hours are `06:00–20:00`. A job must start and end inside that window.
- Jobs start on the hour and must not start before `now`.
- Never overlap two jobs on the same machine.
- Every unit of every feasible order must be scheduled.
- `solarflow`: sort orders by deadline, then priority. For each order pick the
  free block with the lowest estimated grid cost per unit produced, counting
  solar already used by other machines in that hour; ties go to less total
  energy per unit (keeps solar for other orders), then bigger blocks.
- `baseline`: earliest available machine, machine order M1→M4, no solar or
  tariff preference. It must use the same energy-accounting rules so the
  comparison is fair.
- If a deadline cannot be met, put the order in `infeasible` with the earliest
  achievable finish and explain why. Do not silently drop it.
- If solar data is missing for a date, use zeros and add an assumption. Do not
  invent a curve.

Recommended energy accounting (document it in `assumptions`):

- For each hour, total load is the sum of `power_kw` of machines running that
  hour.
- Solar used = `min(solar_kw_for_that_hour, total_load)`.
- Split that solar across the running jobs in proportion to their power draw.
  The rest of each job's energy is grid.
- Cost = grid kWh × tariff price for that hour (fils ÷ 1000 = JOD).
- CO₂ = grid kWh × `0.4585`.
- No solar export and no battery. Solar not used is lost.

### 7.7 Units and rounding

| Quantity | Unit | Format |
|---|---|---|
| Machine power | kW | number |
| Energy per hourly slot | kWh (kW × 1 h) | 2 decimals |
| Cost | JOD | 3 decimals |
| CO₂ | kg | 2 decimals |
| Time | naive `Asia/Amman` | `YYYY-MM-DDTHH:MM` |
| Production | integer units | no decimals |

---

## 8. Workstreams

Each member works on their own branch and their own files. Do not edit another
member's files. Do not merge your own branch to `main`; push it and report.

**Start every workstream with:**

```bash
cd ~/solarflow-ai
git checkout main
git pull origin main
git checkout -b task/<your-task>
```

**Status 8 December:** A's scheduler (72 checks), B's batch controller
(59 checks), and C's database (51 checks) are complete and merged. D's agent
tool layer + scripted no-key test (35 checks) is merged to `main`. C starts the
Telegram Part 2 now. The live key test is deferred until a key exists and must
pass before the first end-to-end run (escalate if none by 9 December).

### Current assignment board (8 December)

Set after the agent merge. Only the owner edits the
listed files; the team lead verifies before merge.

| Owner | Priority | Assigned fix / task | Files | Done when |
|---|---|---|---|---|
| A | P0 | Add `--compare` so both strategies use one forecast fetch; record a canonical baseline-vs-SolarFlow run; expose `fetch_solar()` for D | `src/scheduler.py`, `src/test_scheduler.py`, `PLAN.md` | comparison reproduces; 72+ checks pass |
| A | P1 | Finalize the data source statement and impact paragraph | `PLAN.md` | facts and links re-checked |
| A | P1 | Review the solar-score length bias: a longer low-power block can beat a shorter high-power one | `src/scheduler.py` | decision recorded or score fixed; test added |
| B | P0 | Reject cross-plan duplicate orders with 409; allow multiple jobs per order inside one plan | `src/controller.py`, `src/test_controller.py` | new test + 59+ checks pass |
| B | P0 | Return 503 on legacy `/machines/<id>/start` when `MANAGER_KEY` is unset | same | new test passes |
| B | P1 | Architecture diagram, safety section, 403 evidence clip | docs/video | included in submission |
| C | P0 | Harden `save_order`: reject floats, bools, and empty IDs | `src/database.py`, `src/test_database.py` | new tests + 51+ checks pass |
| C | P0 | Add an actionable legacy-schema guard instead of a raw SQLite error | `src/database.py`, `src/seed.py` | legacy temp DB test passes |
| C | P0 | Telegram Part 2: real agent, plan card, plan-bound approval, honest failures | `src/telegram_bot.py`, `src/test_telegram.py`, `README.md` | `test_telegram.py` passes |
| D | P0 | Agent tool layer + no-key test (merged to `main`) | `src/agent.py`, `src/test_agent.py` | 35 checks pass |
| D | P0 | Live-key smoke test as soon as a key exists | live run | real tool call + reply |
| D | P1 | Two-page technical description and video lead | docs/video | submitted |
| Lead | P0 | `MANAGER_KEY`, stale DB, seed for 16 Dec, `.gitignore`, PLAN hygiene, merge gate | `.env` (local), PLAN | E2E run green |

### Member A — Scheduler and baseline

**Branch:** `task/scheduler`
**Own:** `src/scheduler.py`, `src/test_scheduler.py`
**Also writes:** data source statement, impact section, baseline numbers
**Depends on:** nothing (code against the contract)
**Blocks:** Member D's `run_scheduler` tool and the final comparison

#### Goal

A deterministic, pure-Python planner that turns active orders into the Plan
JSON in section 7.1, for both `solarflow` and `baseline`.

#### Tasks

- [x] Create `src/scheduler.py` with `build_plan(...)` and a small
      `__main__` demo that prints one plan.
- [x] Implement the solarflow greedy planner:
  - [x] sort orders by deadline, then priority;
  - [x] find a free slot on a machine inside work hours and after `now`;
  - [x] split long orders at 20:00 and continue the next workday;
  - [x] prefer high-solar hours, then cheap tariff periods;
  - [x] never overlap jobs on the same machine;
  - [x] schedule every unit of every feasible order.
- [x] Implement `baseline` with the same rules but earliest-slot, M1→M4.
- [x] Compute per-order and total solar kWh, grid kWh, cost, CO₂, on-time/late.
- [x] Put impossible orders in `infeasible` with the earliest achievable finish.
- [x] Add assumptions to the plan, including the solar-allocation rule.
- [x] Write `src/test_scheduler.py` using only fixed local inputs. **No network,
      no LLM, no database.**
- [x] Add tests for: two simple orders; long job split across days; zero solar;
      impossible deadline; overlap prevention; baseline differs from solarflow;
      totals add up.
- [x] Write the data source statement (see section 11.2) — draft in `docs/DATA_SOURCES.md`.
- [x] Compute one baseline-vs-SolarFlow comparison and save the exact command
      and output for Member D's technical description (changelog 9 Dec, README, technical description).

#### Acceptance

```bash
cd ~/solarflow-ai
./venv/bin/python src/test_scheduler.py
```

- All tests pass.
- The printed plan matches the contract and can be read by a human.
- Two jobs never overlap on the same machine.
- Every job ends by 20:00 and starts at or after `now`.
- The number of scheduled units equals the order's units for feasible orders.
- `baseline` and `solarflow` use the same orders, factory, and solar data.

**Verified 7 December 2026:** `./venv/bin/python src/test_scheduler.py` → 72
checks pass. Real-data dry run with `--now 2026-12-05T08:00` scheduled all 8
sample orders; solarflow used 588.33 kWh solar / 453.67 kWh grid / 30.36 JOD /
208.00 kg CO₂, while baseline used 333.94 kWh solar / 723.06 kWh grid /
47.33 JOD / 331.52 kg CO₂. These are simulation outputs, not measurements.

#### Reporting

Post the branch, commit, test command, and the full test summary. If a deadline
is impossible under the current rules, do not hide it; report it.

---

### Member B — Batch controller, queue, and approval enforcement

**Branch:** `task/batch-controller` (merged into `main` at `0f698e7`)
**Own:** `src/controller.py`, `src/test_controller.py`
**Also writes:** architecture diagram, safety section, 403 evidence clip
**Depends on:** the contracts only; can start immediately
**Blocks:** Member C's Telegram approve flow and the end-to-end demo

#### Goal

The controller becomes the enforcement point: a plan is accepted only with a
valid, unused manager approval, and the factory executes a per-machine queue.

#### Tasks

- [x] Add `MANAGER_KEY` handling. Read it from the environment on each request.
      If it is not set, return 503 for approval and scheduling routes.
      Never log the key.
- [x] Change `POST /reset` to accept an optional
      `{"clock": "2026-12-16T08:00"}`; keep the no-body reset working.
- [x] Change `POST /approve/<approval_id>`:
  - [x] require header `X-Manager-Key`;
  - [x] require body `{"plan_id": "PLAN-..."}`;
  - [x] store `{plan_id, approved_at, used: false}`;
  - [x] return 403 for a missing/wrong key, 400 for a missing plan ID.
- [x] Add `POST /schedule`:
  - [x] require a valid, unused approval;
  - [x] require `approval.plan_id == plan.plan_id`;
  - [x] validate every job: known machine, positive integer units, start on
        the hour, not in the past, inside 06:00–20:00, end by 20:00, no
        overlap with another job in the plan, the existing queue, or a
        running job;
  - [x] validate all jobs before changing anything;
  - [x] on success, mark the approval used and load the queue;
  - [x] return 400/403/409 with a clear error and no state change.
- [x] Build a per-machine queue. `POST /tick` must:
  - [x] start jobs whose start time has arrived;
  - [x] produce units at `units_per_hour`, capped by remaining units;
  - [x] finish jobs, add history, and start the next queued job on that machine;
  - [x] keep the existing clock and meter behavior.
- [x] Add `GET /schedule` returning each machine's queue and current job.
- [x] Keep `/machines/<id>/start` as a legacy manual path, but apply the same
      approval rules. New demo flow uses `/schedule`.
- [x] Update the existing 18 tests for the manager key and new behavior.
- [x] Add tests for: no key, wrong key, reused approval, plan-ID mismatch,
      one bad job in a good plan (atomicity), overlap, past start, outside work
      hours, NaN/non-integer units, and queue execution in order.

#### Acceptance

```bash
cd ~/solarflow-ai
./venv/bin/python src/test_controller.py
```

- All old checks still pass after updating them for the key.
- New tests pass.
- A request without approval or with a wrong key returns 403, and no machine
  state changes.
- A plan with one invalid job returns 400, and the approval remains unused.
- A valid plan queues jobs; repeated `/tick` calls finish them in order.
- `GET /schedule` shows the queue.

#### Security evidence for the video

Record a short terminal clip:

```bash
curl -i -X POST http://127.0.0.1:5000/schedule \
  -H "Content-Type: application/json" \
  -d '{"approval_id":"missing","plan":{"plan_id":"PLAN-x","jobs":[]}}'
# Expected: HTTP/1.1 403
```

Show that the agent's tool list has no approve/schedule tool. Show the bot
sending the key, never the agent.

---

### Member C — Database first, then Telegram

Work in two stages. Merge the database before starting Telegram, because the
agent needs it.

#### Part 1 — Database

**Branch:** `task/database`
**Own:** `src/database.py`, `src/seed.py`, `src/test_database.py`
**Depends on:** nothing
**Blocks:** Member D's agent, the bot's plan storage, the final report

##### Tasks

- [x] Add `orders`, `plans`, and `events` tables from section 7.5.
- [x] Make the DB path configurable with `SOLARFLOW_DB`; default to
      `data/solarflow.db`.
- [x] Replace the silent `INSERT OR REPLACE` with insert-only `save_order`.
      A duplicate order ID must raise `ValueError`; updates use
      `update_order_status`.
- [x] Implement `get_order`, `get_active_orders`, `create_plan`, `get_plan`,
      `set_plan_status`, and `log_event`.
- [x] Store plans as JSON text and return parsed dicts.
- [x] Add `src/seed.py`:
  - [x] `--start 2026-12-16T08:00` shifts all sample deadlines by the same
        number of days, preserving their relative spacing;
  - [x] seeds the orders once, without duplicating on re-run;
  - [x] prints what it inserted.
- [x] Write `src/test_database.py` against a temporary DB. It must never touch
      `data/solarflow.db`.
- [x] Add tests for duplicate IDs, active-order filtering, plan round-trip,
      status updates, event logging, and seed date shifting.

##### Acceptance

```bash
cd ~/solarflow-ai
./venv/bin/python src/test_database.py
./venv/bin/python src/seed.py --start 2026-12-16T08:00
```

- All tests pass.
- Running seed twice does not duplicate orders.
- The seeded deadlines are on and after 16 December.
- No test creates or modifies `data/solarflow.db`.

#### Part 2 — Telegram bot and approval flow

**Branch:** `task/telegram` (branch from the merged `main` after the database,
agent, and controller contracts are in)
**Own:** `src/telegram_bot.py`, `src/test_telegram.py`
**Depends on:** Member B's `/approve` and `/schedule`, Member D's agent return
value
**Also writes:** `README.md`

##### Tasks

- [x] Delete the fake `ask_agent` fallback completely. If the real agent cannot
      be imported, the bot must fail loudly at startup, not invent a plan.
- [x] Call the real agent with `await asyncio.to_thread(ask_agent, user_id, text)`.
- [x] Render the reply. If `pending_plan_id` is set, load the plan from the DB
      and show a short approval card:
  - [x] orders and machines;
  - [x] solar kWh and grid kWh;
  - [x] cost in JOD;
  - [x] CO₂ in kg;
  - [x] on-time/late counts;
  - [x] Approve and Reject buttons.
- [x] Put `plan_id` in the callback data. **Do not create the approval ID until
      the manager clicks Approve.**
- [x] On Approve:
  - [x] optionally check `MANAGER_USER_ID`;
  - [x] create `approval_id` with `uuid4`;
  - [x] call `/approve/<id>` with `X-Manager-Key` and `plan_id`;
  - [x] call `/schedule` with the exact plan;
  - [x] only then set the DB status to `scheduled`;
  - [x] tell the manager the controller's clock and what was queued.
- [x] On any failure: set the DB status to `failed`, and say clearly that
      **nothing was started**. Never claim success on a failed HTTP call.
- [x] On Reject: set DB status to `rejected`; no controller call.
- [x] Use `asyncio.to_thread` for blocking HTTP calls too, so the bot does not
      freeze.
- [x] Write `src/test_telegram.py` with a test double for `ask_agent` and a
      stub HTTP layer. The test inserts a pending plan, simulates Approve,
      and asserts the call order, the key header, and the failure message.
      This test double is test-only; it must not exist in production code.
- [x] Write `README.md`: requirements, `.env` keys, seed command, start
      controller, start bot, demo case, troubleshooting, and "simulation"
      labels.

##### Acceptance

```bash
cd ~/solarflow-ai
./venv/bin/python src/test_telegram.py
```

- Starting the bot without a real agent raises a clear error; it never returns
  the sample plan.
- The approval card shows real plan numbers.
- Approve calls `/approve` then `/schedule` exactly once.
- Replay/reject/offline paths say nothing was started.
- The manager key appears only in the bot→controller request, never in a
  message, log, or the agent.

---

### Member D — Real LLM agent and final documentation

**Branch:** `task/agent`
**Own:** `src/agent.py`, `src/test_agent.py`, `.env.example`, `requirements.txt`
**Also writes:** two-page technical description, video script/recording
**Depends on:** Member A's scheduler, Member C's database, Member B's controller
**Blocks:** Member C's Telegram integration and the demo

#### Step 0 — Build the tool layer without the key (start 7 December)

The live key is not available yet. Do not wait and do not fake an LLM response.

1. Replace the placeholder `src/agent.py` with real Python: tool schemas, a
   `run_tool(name, arguments)` dispatcher, and an injectable LLM client.
2. Implement and test the controller tools `get_clock()` and
   `get_factory_config()` with real HTTP calls.
3. Write `src/test_agent.py` with a scripted fake client. The test must prove
   the tool executed, its result went back to the model loop, and the tool list
   contains no approve, schedule, or machine-start tool.
4. Add the DB and scheduler tools (`list_orders`, `add_order`,
   `run_scheduler`, `propose_plan`) after Members A and C merge. Do not invent
   data for them.
5. Keep the live Anthropic call behind the injectable client. Tests must not
   need a key or the internet.

#### Step 1 — Live-key smoke test (as soon as a key is available)

1. Get a real Anthropic API key with about $5 of credit. Put it in `.env` only.
2. Set `ANTHROPIC_MODEL` in `.env` to a model that is actually available in the
   Anthropic console. Do not guess an ID.
3. Run one real tool-calling request with `get_clock` against the controller.
4. Confirm the model returns a tool call and a final answer that uses the
   returned clock value.
5. If it fails, tell the team **immediately**. If no key exists by
   **9 December**, escalate that day. The first end-to-end run on 10 December
   is blocked without this test.

#### Tasks

- [x] Replace the placeholder `src/agent.py` with the tool layer, dispatcher,
      and injectable LLM client. The runtime uses the Anthropic SDK; tests use
      a scripted client. Max 8 tool rounds and a timeout.
- [x] System prompt rules:
  - [x] use tools for facts; never invent orders, machines, or solar values;
  - [x] never do arithmetic; copy numbers from tool results;
  - [x] ask the manager when information is missing;
  - [x] propose a plan, never approve or schedule it;
  - [x] keep replies short and include the plan ID.
- [x] Implement tools:
  - [x] `list_orders()` — DB `get_active_orders()`;
  - [x] `add_order(order_id, units, deadline, priority)` — validate, then
        `save_order`; duplicate → friendly error;
  - [x] `get_factory_config()` — `GET /config`;
  - [x] `get_clock()` — `GET /clock`;
  - [x] `get_solar_forecast(date)` — real `solar.py`;
  - [x] `run_scheduler()` — gather active orders, config, forecast for the
        needed dates, tariff; call Member A's `build_plan`;
  - [x] `propose_plan(strategy)` — take the plan `run_scheduler` just
        computed, add `plan_id`, save in DB as `pending_approval`, return the
        ID (the model never passes plan numbers);
  - [x] `create_report(plan_id)` — optional CSV in `reports/`.
- [x] Return exactly `{"reply": str, "pending_plan_id": str | None}`.
- [x] On LLM/network/timeout errors, return an honest apology. Never fall back
      to a fixed sample plan.
- [x] Ensure the agent process never reads `MANAGER_KEY` and has no approve,
      schedule, or machine-start tool.
- [x] Write `src/test_agent.py` with a scripted fake Anthropic client:
      tool call → tool result → final answer. Assert the tool executed, the
      numbers came from the tool, and no arithmetic happened in the model
      layer. No live API in tests.
- [x] Run the manual smoke commands below with a real key (9 Dec, `claude-haiku-5-5`).
- [x] Update `.env.example` with the new variable names (empty values only).
- [x] Write the two-page technical description (draft in `docs/`):
      problem, architecture, tools, approval boundary, data, baseline vs
      SolarFlow, limitations, simulation label.
- [ ] Lead the video script and recording; keep it under 10 minutes.

#### Manual smoke commands

These require the live key. Run them after Step 1 succeeds.

```bash
cd ~/solarflow-ai
./venv/bin/python src/agent.py "What orders are active?"
./venv/bin/python src/agent.py "Add order ORD-9: 500 units by 2026-12-10 17:00, priority 1."
./venv/bin/python src/agent.py "Plan all active orders."
```

#### Acceptance

```bash
cd ~/solarflow-ai
./venv/bin/python src/test_agent.py
```

- The scripted no-key test passes before a live key exists.
- With a real key, the live smoke test produces a real tool call and a real
  reply.
- The live-key smoke test passes before the 10 December end-to-end run.
- The agent asks for missing quantity/deadline instead of guessing.
- `propose_plan` saves the plan `run_scheduler` computed in the same request
  (not a plan typed by the model) and returns a `PLAN-...` ID.
- The agent cannot approve, schedule, or start anything.
- No hard-coded plan or fake tool output exists anywhere in the runtime path.
- The technical description is exactly two pages and labels results as a
  simulation.

---

## 9. Integration and merge plan

### Merge order

1. **Member A `task/scheduler`** — independent, merge when tests pass.
2. **Member C `task/database`** — independent, merge when tests pass.
3. **Member B `task/batch-controller`** — merged 7 December at `0f698e7`.
4. **Member D `task/agent`** — merged 8 December at `0dd75f4`; needs scheduler + database + controller.
5. **`task/integration-fixes`** (Telegram flow, review fixes, docs) — merged 9 December at `652983b`.
6. **Docs/video branch** — final numbers only, after the full run.

Do not merge your own branch. Push it and tell the team lead. The team lead
runs the full test set on `main` before merging the next branch.

### Calendar

| Date | Milestone |
|---|---|
| **Mon 7 Dec** | Everyone creates a branch. A completes the scheduler + 72-check test suite. B writes the failing 403 test. C designs the DB schema. D builds the tool layer + scripted no-key test. Live key test deferred; escalate if no key by 9 Dec. |
| **Tue 8 Dec** | Scheduler and batch controller are already merged; C pushes database. Merge it. |
| **Wed 9 Dec** | Start integration. D has the tool layer + scripted test; run the live-key smoke test if a key exists. **Key checkpoint: escalate today if still blocked.** |
| **Thu 10 Dec** | D pushes agent; C pushes Telegram. Merge. First full end-to-end run. This requires the live key; do not fake it. |
| **Fri 11 Dec** | Fix integration bugs only. No new features. |
| **Sat 12 Dec** | Odd inputs: missing quantity, impossible deadline, huge order, controller offline, LLM timeout. Fresh-clone test. |
| **Sun 13 Dec** | README, technical description, data statement, video, non-builder test. |
| **Mon 14 Dec** | **Submit.** Do not wait for 15 December. |

### End-to-end acceptance scenario

Run this on a clean clone before submission:

1. Clone the repo into a new folder.
2. Create a venv, install requirements, copy `.env.example` to `.env`, fill
   keys.
3. Start the controller.
4. Seed the DB for `2026-12-16T08:00`.
5. Reset the controller to the same clock and call `/solar/sync`.
6. Start the bot.
7. Send: "Plan all active orders."
8. Confirm the agent used real tools and returned a pending plan.
9. Confirm the card shows the plan's solar/grid/cost/CO₂/deadline numbers.
10. Press Approve.
11. Confirm `GET /schedule` contains the jobs and the DB says `scheduled`.
12. Tick until all jobs finish; confirm `GET /history`.
13. Run the baseline plan for the same orders and record the comparison.
14. Run the no-approval request and confirm 403.
15. Record the screen.

If any step fails, the submission is not ready.

### What to cut if time is short

Cut in this order:

1. `create_report` CSV.
2. `solar_bridge.py`.
3. Pause/resume or dashboard queue view.
4. Automatic replanning.
5. Hosting.

Do **not** cut: real tools, human approval, tests, README, data statement,
technical description, or video.

---

## 10. Definition of done

A deliverable is done only when all of these are true:

- [ ] It runs from a fresh clone using only `README.md`.
- [ ] Its tests pass with the documented command.
- [ ] It uses real HTTP calls and real data where the design says "real".
- [ ] No fake fallback, fixed plan, or invented tool result is in the runtime.
- [ ] No secret or personal data is committed.
- [ ] Numbers shown to judges are computed by Python and labelled as a
      simulation.
- [ ] `PLAN.md` is updated and pushed with the change.
- [ ] A teammate who did not write it has run it once.

### Submission checklist

- [ ] Working prototype runs locally.
- [ ] Code is on GitHub `main`.
- [ ] `README.md` covers install, keys, run, sample case, sample inputs; `docs/RUNNING.md` covers seed, Telegram, troubleshooting.
- [ ] Two-page technical description is finished.
- [ ] Data source statement is finished.
- [ ] Video is 10 minutes or less and shows a real run.
- [ ] Telegram token rotated; old token no longer works.
- [ ] `.env` is not in the repo or the video.
- [ ] Every impact number is labelled "simulation".
- [ ] Live LLM smoke test passed with a real key.
- [ ] Fresh-clone test passed.
- [ ] Submitted on 14 December.

---

## 11. Risks and open decisions

### 11.1 Risk register

| Risk | Impact | Mitigation | Owner |
|---|---|---|---|
| Anthropic key not available yet | No real agent, disqualification | D builds the tool layer + no-key test now; run the live smoke test as soon as a key exists; escalate if none by 9 Dec; never fake | D |
| ~~Old Telegram token in Git history~~ | Account takeover / leaked bot | **Resolved 13 Dec**: revoked in BotFather, `.env` purged from all history, branches force-pushed; tokens only in git-ignored `.env` | C |
| Fake fallback remains in bot | Judges see fake results → disqualification | Delete it; fail loudly; test the failure path | C |
| Sample deadlines are 5–9 Dec | Demo looks late | `seed.py --start 2026-12-16T08:00` + reset clock | C |
| Controller state is in memory | Restart loses queue/approvals | Reset and seed before every demo; do not restart mid-run | B |
| Open-Meteo unavailable | Zero solar, weak comparison | Pre-fetch cache; keep fallback; say "fallback" on screen | A |
| ~~Scheduler solar score can prefer a longer low-power block~~ | Fixed on `task/integration-fixes`: score is grid cost per unit, with fixed-input tests | — | A |
| Stale `data/solarflow.db` from the old schema | Seed crashes with a raw SQLite error | C adds a schema guard; lead archives and reseeds before the demo | C / Lead |
| Forecast horizon for 16–17 Dec | No real curve | Fetch on the demo day; cache; do not fake values | A |
| LLM latency or cost | Slow demo, surprise bill | Max tool rounds, timeout, short replies, $5 budget | D |
| LLM does arithmetic | Wrong claims | Tools return numbers; prompt forbids math; tests assert it | D |
| Scope creep | Nothing finishes | Cut list in section 9 | Everyone |
| Merge conflicts | Lost time | Own files only; pull `main` before push | Everyone |
| ~~`telegram_bot.py` still calls the old 6-argument `save_order`~~ | Fixed on `task/integration-fixes`: bot rewritten against the new DB API | — | C |
| A second plan could overlap the queued first plan | Controller rejects it with 400 mid-demo | Fixed on `task/integration-fixes`: `run_scheduler` passes `GET /schedule` as `busy`; scheduled orders become `planned` | A / D |

### 11.2 Data source statement (Member A writes the final version)

Use these facts, then re-check the links and prices before submission:

- **Solar:** Open-Meteo forecast API, hourly `shortwave_radiation`, location
  Irbid, Jordan (32.55 N, 35.85 E), timezone `Asia/Amman`. Free for
  non-commercial use, no API key. Radiation is converted to PV power with an
  80 kW peak array and a 0.8 loss factor. Source: <https://open-meteo.com/>.
- **Tariff:** Energy & Minerals Regulatory Commission (EMRC), Jordan,
  medium-industry time-of-use tariff in force since July 2024. Periods used:
  05:00–14:00 at 59 fils/kWh; 14:00–17:00 and 23:00–05:00 at 69 fils/kWh;
  17:00–23:00 at 79 fils/kWh. Re-check the current published prices before the
  final submission.
- **Emission factor:** 0.4585 kg CO₂ per kWh, Jordan Ministry of Environment,
  National Cooling Strategy 2024. Re-check the citation.
- **Factory, machines, orders:** synthetic, created for this prototype. They
  do not represent a real company.
- **Results:** all cost, CO₂, and savings figures are simulation outputs, not
  measurements.

### 11.3 Decision log

| Date | Decision | Reason |
|---|---|---|
| 6 Dec 2026 | Solar forecast is real; factory is simulated | Real data is credible; a real factory is out of scope |
| 6 Dec 2026 | Local prototype, no hosting | The guide accepts it; hosting adds risk |
| 7 Dec 2026 | Agent proposes, bot approves, controller enforces | Human approval must be real and auditable |
| 7 Dec 2026 | Scheduler emits one shared Plan JSON | Lets A, B, C, D work independently |
| 7 Dec 2026 | Controller state stays in memory | Simpler; reset before each demo |
| 7 Dec 2026 | Plan is a living document | Team works separately; one source of truth |
| 7 Dec 2026 | First tasks reordered: A scheduler first; D builds the tool layer without a key | No live API key today; keep moving without fake LLM output |
| 7 Dec 2026 | Live-key test deferred until a key exists; checkpoint 9 Dec | The key is a hard dependency for the real agent and the end-to-end demo |
| 7 Dec 2026 | The database logs every order and plan status change as an event automatically | The approval trail must be auditable without relying on callers |
| 7 Dec 2026 | `create_plan` writes `plan_id` into the stored JSON; `set_plan_status` keeps `approval_id`/`error` when they are omitted | Preserves the plan contract and the approval ID as a plan moves to scheduled |
| 7 Dec 2026 | Agent tools receive an injectable context (controller HTTP, solar, DB, tariff) | No-key tests stay offline while production uses the real HTTP and solar modules |
| 12 Dec 2026 | Match the Phase 1 proposal PDF exactly: OR-Tools CP-SAT refines the greedy plan; the main plan keeps each order on one machine so "split across two machines" is a real alternative; extended shift 05:00–22:00 from `factory.json` is accepted by the controller; monitoring proposes replacement plans that need a new approval | The judges compare the prototype with the proposal; every promised tool and step should exist |
| 12 Dec 2026 | CP-SAT runs with 8 interleaved workers and a deterministic time limit (1.5 deterministic s, about 2–5 s) and is kept only if not more expensive than greedy | Same plan on every run and computer, fast enough for the chat, never worse than before |

---

## 12. Team rules

### Branches and commits

```bash
git checkout main
git pull origin main
git checkout -b task/<your-task>
# work only on your files
./venv/bin/python src/test_<your-area>.py
git add <your files> PLAN.md
git commit -m "Short, specific message"
git push -u origin task/<your-task>
```

- One branch per workstream. Do not commit directly to `main`.
- Pull `main` before you start and before you push.
- Do not merge your own branch.
- Never commit `.env`, `data/solarflow.db`, `data/solar_curve.json`,
  `reports/`, `__pycache__/`, or `.DS_Store`.
- Do not force-push a shared branch.

### Code rules

- Python does the maths. The LLM only chooses tools and copies results.
- No fake tool results in the runtime.
- No API keys or personal data in code, tests, screenshots, or videos.
- Keep functions small and readable; this is a beginner team.
- Add a test for every behavior you add.
- Do not change another member's file without asking.
- Do not change the problem, the track, or the data sources' meaning.

### End-of-day report

Send this to the team every day:

```text
Branch:
Commit:
Files:
Test command:
Test output:
Blockers:
Next step:
```

If you are blocked for more than half a day, say so. Silent blockers are how
deadlines are missed.

---

## 13. Demo script

Target: **9 minutes**, maximum 10. Record on the final `main`, not a branch.

| Time | What to show | What to say |
|---|---|---|
| 0:00–0:45 | Title, problem | Factory pays peak prices and emits CO₂; solar is wasted |
| 0:45–1:45 | Architecture diagram | Real Open-Meteo, real LLM, Python scheduler, human approval |
| 1:45–2:45 | `GET /dashboard`, `/solar/sync` | Show real forecast source and the solar meter |
| 2:45–4:00 | Telegram: "Plan all active orders" | Agent calls tools; show plan card with cost/CO₂/deadlines |
| 4:00–5:00 | Approve | Bot creates approval, controller queues jobs |
| 5:00–6:00 | `GET /schedule`, tick | Jobs execute; history fills |
| 6:00–7:00 | 403 proof | No approval → controller refuses; agent has no approve tool |
| 7:00–8:00 | Baseline comparison | Same orders, same data; label it simulation |
| 8:00–9:00 | Limitations, data sources, close | Synthetic factory, real forecast/tariff/factor |

Rules for the recording:

- One continuous real run where possible. If you cut, do not hide a failure.
- Show the terminal and the UI, not only slides.
- Never show `.env`, tokens, keys, or personal data.
- Say "simulation" when showing cost/CO₂ results.
- Keep it under 10:00; 9:00 is safer.

---

## 14. Plan maintenance (required in every change)

**Anyone who edits the repo must update this plan and push it in the same
branch/PR.** This includes code, data, docs, demo scripts, and configuration.

Before you push, do all of these:

- [ ] Update the **snapshot date** and, if known, the **code snapshot commit**
      at the top. The team lead refreshes the commit hash after each merge.
- [ ] Update the status table in section 3.
- [ ] Tick the checkboxes you completed; add notes for partial work.
- [ ] Add or change the shared contract if an interface changed.
- [ ] Add a row to the decision log if you made a decision.
- [ ] Add a row to the changelog below.
- [ ] Add a risk if you discovered one.
- [ ] Check that no secret or personal data is in the diff.

Do not merge code that leaves `PLAN.md` describing an older reality. If you are
unsure where to put an update, add it to the changelog and tell the team.

---

## 15. Changelog

| Date | Member | Branch | Change |
|---|---|---|---|
| 6 Dec 2026 | Team | `task/solar-forecast` | Real Open-Meteo forecast, cache, fallback, `/solar/sync`, dashboard auto-sync; merged to `main` at `008c51b` |
| 7 Dec 2026 | Team | `main` | Added this living plan with status, contracts, workstreams, and submission checklist |
| 7 Dec 2026 | Team | `main` | Reordered first tasks: A scheduler first; D builds tool layer + no-key test; live key smoke deferred until key available (escalate by 9 Dec) |
| 7 Dec 2026 | A | `task/scheduler` | Added `src/scheduler.py` + `src/test_scheduler.py`; 72 checks pass; solarflow vs baseline dry run completed |
| 7 Dec 2026 | Team | `main` | Merged `task/scheduler` into `main` at `d0273ea`; scheduler and existing controller/solar tests pass |
| 7 Dec 2026 | Member B | `task/batch-controller` | Batch controller: `MANAGER_KEY` enforcement, plan-bound single-use approvals, atomic `POST /schedule`, per-machine queue + `/tick`, `GET /schedule`, clock-aware `/reset`; 59 controller checks pass |
| 7 Dec 2026 | Team | `main` | Merged `task/batch-controller` into `main` at `0f698e7`; controller, scheduler, and solar tests pass |
| 7 Dec 2026 | C | `task/database` | Added `src/database.py`, `src/seed.py`, `src/test_database.py`; 51 checks pass; temp DB only |
| 7 Dec 2026 | Team | `main` | Merged `task/database` into `main` at `1ed61b3`; database, scheduler, and controller tests pass |
| 7 Dec 2026 | D | `task/agent` | Real agent tool layer: 8 tools, injectable Anthropic client, 8-round cap, honest errors; `src/test_agent.py` → 35 checks pass with no key; `.env.example` updated; `data/solar_curve.json` git-ignored |
| 7 Dec 2026 | Lead | `task/agent` | Unblocked local demo: generated `MANAGER_KEY` in `.env`, archived the pre-merge `data/solarflow.db`, seeded 8 orders for 2026-12-16, verified approve/schedule with the key |
| 7 Dec 2026 | D | `task/agent` | Real no-LLM integration check: agent tools read the controller clock + real Open-Meteo, built an 11-job plan from the 8 seeded orders (0 infeasible), and stored it as `pending_approval` |
| 8 Dec 2026 | Team | `main` | Merged `task/agent` into `main` at `0dd75f4`; 227 checks pass (agent 35, controller 59, scheduler 72, database 51, solar 10) |
| 12 Dec 2026 | Team | `main` | Merged `task/network-and-live-clock` and `task/match-proposal` into `main` at `3d9d4c2`; 744 checks pass (scheduler 336, controller 82, database 73, agent 111, telegram 96, cli 36, solar 10) |
| 12 Dec 2026 | Team | `task/match-proposal` | Prototype now matches the Phase 1 proposal PDF: **OR-Tools CP-SAT** refines the greedy plan (min grid cost with shared solar, changeover penalty, deterministic, never worse than greedy; `engine` field in plans); per-order machine limit; main plan = one machine per order; `compare_alternatives` tries split-across-two-machines, priority-first, extended shift (05:00–22:00), deliver-late and returns the best three with impact on other orders; `high_cost` flag triggers alternatives; **monitoring** (step 8): `check_plan_forecast` recomputes unstarted jobs and offers a `replan`, bot re-checks approved plans every `MONITOR_MINUTES` and sends a replacement card, `/monitor` in the terminal; controller `replaces_plan_id` withdraws only unstarted jobs after approval, new plan status `replaced`; controller **command log** (`GET /commands`, QUEUE/START/FINISH/CANCEL; `/commands` in the terminal); **PDF reports** (`src/reports.py`, fpdf2) for plans and months; approval card shows option, shift, risks; `get_tariff` tool; tariff has **medium + large industry** (6 prices) with `tariff_class` in `factory.json`; **20 sample orders** in three weekly batches (`seed.py --batch`, `cli.py --batch`); weather adds temperature and cloud cover; `src/fetch_weather.py` stores **720 hourly records** (30 days) in `data/weather_30d.csv`. Docs rewritten. 744 checks (scheduler 336, controller 82, database 73, agent 111, telegram 96, cli 36, solar 10). Live end-to-end over HTTP with the real forecast and a live `claude-haiku-5-5` run passed |
| 12 Dec 2026 | Team | `task/network-and-live-clock` | Bot survives slow internet: 30 s Telegram timeouts, 3 send retries, immediate working notice + typing indicator, one-line error handler; an undelivered card leaves the plan pending. Live clock: the controller starts at the real current hour, `POST /reset` with no body returns to the last start (was a fixed 5 Dec), `{"clock":"now"}` supported; `seed.py --start now` shifts deadlines so the first is ≥ 10 h ahead; `cli.py` starts from now by default (`--start` for a fixed date); dashboard gets a forward-only Go to date/time control. README examples use relative dates. 456 checks |
| 12 Dec 2026 | Team | `main` | Merged `task/judge-cli` and `task/proposal-features` into `main` at `1f9e8ee`; 442 checks pass (scheduler 108, controller 69, database 65, agent 88, telegram 73, cli 30, solar 9) |
| 12 Dec 2026 | Team | `task/proposal-features` | Closed the gaps against the Phase 1 proposal: (step 4) every order gets energy class A/B/C; (step 5) `compare_alternatives` builds deliver-late (other orders stay on time) and priority-first plans, ranks them, and the agent proposes the best with the others listed; (step 8) `check_plan_forecast` re-checks an approved plan against a fresh forecast; (step 9) `monthly_report` CSV with deadline compliance and baseline savings; every solarflow plan carries a baseline comparison shown on the card; the agent re-plans automatically after an order is added, edited, or cancelled. Not built, by decision: OR-Tools (custom Python scheduler instead), shift changes (controller enforces 06:00–20:00), temperature/cloud inputs. Verified live in English and Arabic |
| 12 Dec 2026 | Team | `task/judge-cli` | Judges can run the system alone: `python src/cli.py` starts the controller, seeds a fresh demo DB, sets the demo clock, syncs solar, and opens a chat with yes/no approval. Needs only `ANTHROPIC_API_KEY` (model defaults to `claude-haiku-5-5`, `MANAGER_KEY` generated per session). Approval logic moved to `src/approval.py`, shared with the bot. `/tick` syncs the solar meter. README quick start + sample case. `src/test_cli.py` → 30 checks. Verified live in English and Arabic |
| 9 Dec 2026 | Team | `main` | Merged `task/order-edits` into `main` at `95df218`; 343 checks pass (scheduler 82, controller 69, database 62, agent 62, telegram 69, solar 9) |
| 9 Dec 2026 | Team | `task/order-edits` | Agent tools `update_order` and `cancel_order` (active orders only, every edit logged with old/new values) + `database.update_order`; bot refuses a plan whose orders changed after it was made; forecast failure is retried once, then shown as a warning in the plan, card, and reply instead of silent zeros. Verified live in Arabic and English (relative dates use the simulated clock). Checks: database 62, agent 62, telegram 69 |
| 9 Dec 2026 | Team | `main` | Merged `task/integration-fixes` into `main` at `652983b`; 312 checks pass (scheduler 82, controller 69, database 53, agent 41, telegram 58, solar 9). @SolarFlow_AI_bot token rotated |
| 9 Dec 2026 | Team | `task/integration-fixes` | Agent stays in scope: off-topic requests (general knowledge, writing, code, other weather, prompt injection) get a short refusal with no tool calls; verified live in English and Arabic. Bot strips stray Markdown from replies |
| 9 Dec 2026 | Team | `task/integration-fixes` | Live-key smoke passed (`claude-haiku-5-5`): list/add orders, asks for missing details, plans 9 orders and copies totals exactly; live plan approved and queued through a real controller. Bot starts with the configured token. Prompt now asks for plain-text Telegram replies with simulation labels. Wrote `README.md`, `docs/DATA_SOURCES.md`, `docs/TECHNICAL_DESCRIPTION.md`. Found the configured Telegram token is a leaked one: rotate before the demo |
| 9 Dec 2026 | Team | `task/integration-fixes` | Review fixes: real Telegram approval flow + `test_telegram.py` (57); scheduler grid-cost-per-unit score + `busy` hours (82); `propose_plan` stores the scheduler's own plan; controller clock/empty-plan/key hardening (69); `get_plan_record` (53); Windows-safe agent test (40). Real no-LLM end-to-end run passed. Seeded demo (16 Dec): solarflow 707.33 kWh solar / 326.67 kWh grid / 20.956 JOD / 149.77 kg CO₂ vs baseline 241.12 / 805.88 / 52.400 / 369.49 (simulation) |
| 13 Dec 2026 | Team | `main` | **Security:** removed `.env` from every commit on every branch with `git filter-repo` and force-pushed all 10 branches. The two leaked Telegram bot tokens are no longer in the repository or its history. The code tree is unchanged (same tree hash) and all tests still pass. The live token for @SolarFlowAI_Bot was revoked in BotFather the same day (verified dead: `getMe` returns Unauthorized). Commit hashes in older changelog rows refer to the pre-rewrite history. |
|  |  |  |  |
| 13 Dec 2026 | Team | `main` | Phase 2 guide check: technical description cut to ~2 pages and adds LLM choice (Haiku 5.5) and estimated monthly cost (~$7); data statement names the guide's three categories; `.env.example` defaults `ANTHROPIC_MODEL=claude-haiku-5-5` |
| 13 Dec 2026 | Team | `main` | Shortened `README.md` to the guide's four parts (requirements, run steps, sample inputs, sample case with expected output, ~100 lines); moved Telegram setup, settings, tests, file map, and troubleshooting to new `docs/RUNNING.md` |
|  |  |  |  |

---

*End of plan. Keep it current.*
