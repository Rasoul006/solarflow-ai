# SolarFlow AI — Technical Description

RoboCraft 2.0.0 · Green Economy & Energy track · Local prototype

> All cost, energy, and CO₂ figures below are **simulation outputs** from a
> synthetic factory using real forecast, tariff, and emission data.

## 1. Problem

Jordanian factories on the EMRC time-of-use tariff pay 59–79 fils/kWh (medium
industry) or 110–130 fils/kWh (large industry), and every grid kWh emits about
0.46 kg CO₂. Many have rooftop solar, yet production is usually scheduled "as
early as possible", without looking at the sun or the tariff. Solar output is
wasted at midday while heavy loads run on grid power at other hours.

## 2. Solution

SolarFlow AI is an AI agent that schedules all of a factory's orders together
by deadline, machine capacity, forecast solar, and tariff. The manager talks
to it in Telegram (or a terminal chat). It proposes a plan with its cost, CO₂,
and risks, and runs nothing until the manager approves. The factory controller
enforces that rule.

## 3. Architecture

```text
Manager ─► Telegram bot ─► LLM agent (Claude, Anthropic tool calling)
   ▲            │              ├─ controller: config, clock, queue (HTTP)
   │            │              ├─ Open-Meteo: radiation, temperature, cloud (HTTP)
   │            │              ├─ tariff + emission factor file (EMRC, MoEnv)
   │            │              ├─ SQLite: orders, plans, events
   │            │              ├─ scheduler: greedy pass + OR-Tools CP-SAT
   │            │              └─ report generator (CSV + PDF)
   │            │  Approve
   │            ├─ POST /approve/<id>  + X-Manager-Key
   │            └─ POST /schedule      + approval + exact plan
   │                      ▼
   │         Simulated controller ─► queue ─► /tick ─► command log, dashboard
   └── monitor: re-checks approved plans against the latest forecast
```

## 4. Agent workflow (proposal steps 1–9)

The agent picks its next tool from what it finds; the steps are not a fixed
script. It has 14 tools, all read, plan, propose, or report. None approves,
schedules, or starts a machine.

| Step | What happens | Tools |
|---|---|---|
| 1 Plan | Asks for missing order details; refreshes a stale forecast | `get_clock`, `list_orders` |
| 2 Gather | Orders, machines, forecast, tariff, emission factor | `list_orders`, `get_factory_config`, `get_solar_forecast`, `get_tariff` |
| 3 Schedule | All active orders together, not only the new one | `run_scheduler` |
| 4 Classify | A = on time on solar, B = on time with grid, C = late/impossible | in every plan |
| 5 Alternatives | On class C or high cost: split across two machines, priority first (delays lower priority), extended shift, deliver late; best three | `compare_alternatives` |
| 6 Approval | Telegram card: plan, solar/grid split, cost, CO₂, impact on other orders, risks | `propose_plan` + bot buttons |
| 7 Execute | After approval: plan queued in the simulated controller, every QUEUE/START/FINISH/CANCEL logged, DB updated, Telegram confirmation | bot → controller |
| 8 Monitor | Re-checks approved plans every hour; on a significant change recomputes the unstarted jobs and asks for a new approval | `check_plan_forecast`, bot monitor |
| 9 Report | Monthly CSV + PDF: energy, cost, CO₂, deadline compliance, savings | `monthly_report`, `create_report` |

Orders can also be added, edited, or cancelled in the chat. Every fact comes
from a tool; the prompt forbids invented numbers and arithmetic, and
`propose_plan` stores only the plan Python computed, never numbers typed by
the model.

## 5. Scheduler (OR-Tools)

`build_plan()` is deterministic and makes no network or LLM calls.

1. **Greedy pass.** Orders by deadline (or priority for the "priority first"
   option). For each order it reserves machine-hours inside the shift, never
   overlapping a machine or jobs already queued, choosing the block with the
   lowest estimated grid cost per unit. It proves feasibility and lists
   impossible orders with the reason and earliest finish.
2. **OR-Tools CP-SAT.** The greedy plan is a hint for a CP-SAT model: a
   boolean per (order, machine-hour) before the order's deadline; one order
   per machine-hour; enough units per order; at most *k* machines per order;
   grid draw per hour = max(0, total load − solar), including jobs already
   queued. The objective is minimum grid cost, plus a small changeover
   penalty per machine start. The solver uses 8 interleaved workers and a
   deterministic time limit, so the same inputs give the same plan on any
   computer (2–5 s). Each machine's chosen hours are then handed out
   earliest-deadline-first, which keeps jobs long without changing any cost.
   If CP-SAT is not cheaper, the greedy plan is kept and the plan says so.

The main plan keeps each order on one machine (*k* = 1). The alternatives
change one rule each: *k* = 2, priority order, the extended shift
(05:00–22:00 from `factory.json`), or late delivery.

**Energy accounting (same for every plan).** Per hour, solar used =
min(forecast, load), shared in proportion to machine power; the rest is grid.
Cost = grid kWh × the hour's tariff price; CO₂ = grid kWh × 0.4585 kg. No
battery, no export.

## 6. Human approval boundary

| Actor | Can | Cannot |
|---|---|---|
| Agent | read data, plan, propose, write reports | approve, schedule, start a machine, read `MANAGER_KEY` |
| Bot | create an approval after the manager presses Approve | approve on its own |
| Controller | validate and queue an approved plan; replace an old plan's unstarted jobs when the approved plan says so | accept a plan without a valid approval |

Each approval is bound to one `plan_id` and works once (replay 409, mismatch
400, missing approval or key 403). `POST /schedule` is all-or-nothing. A
replacement plan from step 8 withdraws only the old plan's jobs that have not
started, and only after its own approval. The agent never changes a
customer's deadline, adds charges, or drives real equipment.

## 7. Data

- **Weather:** Open-Meteo hourly shortwave radiation, temperature, and cloud
  cover for Irbid (32.55 N, 35.85 E); PV = radiation/1000 × 80 kW × 0.8.
  `src/fetch_weather.py` stores 30 days (720 hourly records) in
  `data/weather_30d.csv`. CC BY 4.0.
- **Tariff:** EMRC time-of-use, July 2024: medium 59/69/79, large
  110/120/130 fils/kWh (6 prices). The factory's class is set in
  `factory.json`.
- **Emissions:** 0.4585 kg CO₂e/kWh, Ministry of Environment (2024).
- **Synthetic:** a factory with 4 machines and an 80 kWp array; 20 orders a
  month in three weekly batches, 5–10 active per run.

Details: `docs/DATA_SOURCES.md`.

## 8. Results (simulation)

Batch 1 (8 orders, 5,000 units), start 13 December 2026 08:00, real
Open-Meteo forecast fetched 12 December 2026, medium-industry tariff:

| Plan | Solar kWh | Grid kWh | Cost (JOD) | CO₂ (kg) | On time |
|---|---:|---:|---:|---:|---:|
| Baseline: earliest start, no optimisation | 364.46 | 692.54 | 45.322 | 317.52 | 8 / 8 |
| Greedy solar-first, one machine per order | 685.72 | 330.28 | 21.935 | 151.45 | 8 / 8 |
| SolarFlow main plan (OR-Tools) | 688.97 | 336.03 | 20.372 | 154.06 | 8 / 8 |
| Alternative: split across two machines | 714.60 | 306.40 | 18.608 | 140.49 | 8 / 8 |

Batch 2 (6 orders) on the same dates: baseline 33.306 JOD → main plan
7.171 JOD (−78%) → split option 2.723 JOD, all on time. The same orders,
forecast, tariff, and accounting are used for every row; the saving comes only
from *when* and *where* jobs run. OR-Tools minimises cost, so it may move a
little grid energy into cheaper hours (batch 1: +5.75 kWh grid for −1.563 JOD).

## 9. Verification

There are 744 automated checks in seven plain-Python test scripts:
scheduler (machine limits, OR-Tools never worse than greedy, repeatable,
tariff classes), controller (approval rules, extended shift, command log,
plan replacement), database and seeding, agent tools (scripted fake LLM),
Telegram flow and monitor, terminal demo, and solar. A live run on
12 December 2026 used a real controller over HTTP and the real forecast:
plan → alternatives → approve → 29 jobs queued and logged → tick → forecast
check → CSV + PDF reports. A live run with `claude-haiku-5-5` made real tool
calls and copied every number exactly. Test doubles exist only inside the
tests.

## 10. Limitations and next steps

The factory and orders are synthetic and the PV model is a single linear
conversion. The "actual" solar in step 8 is the latest real forecast fed to
the simulated meter, not a measured meter. CP-SAT stops at a time limit, so a
plan is the best found, not a proven optimum. The controller keeps its state
in memory. A real factory needs a commercial weather plan and connections to
real meters; next steps are meter data, a battery model, and a pilot.
