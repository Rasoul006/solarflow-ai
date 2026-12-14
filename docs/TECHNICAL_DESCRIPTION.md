# SolarFlow AI — Technical Description

RoboCraft 2.0.0 · Green Economy & Energy track · Team 3lBaraka

> All cost, energy, and CO₂ figures are **simulation outputs** from a synthetic
> factory using real forecast, tariff, and emission data.

## 1. Problem and solution

Jordanian factories on the EMRC time-of-use tariff pay 59–79 fils/kWh (medium
industry) or 110–130 (large), and each grid kWh emits about 0.46 kg CO₂. Many
have rooftop solar, but production runs "as early as possible", so midday solar
is wasted. SolarFlow AI is an AI agent that schedules all active orders
together by deadline, machine capacity, solar forecast, and tariff. The manager
talks to it in Telegram (or a terminal chat). It proposes a plan with cost,
CO₂, and risks, and nothing runs until the manager approves.

## 2. Architecture and tools

```text
Manager ─► Telegram bot ─► LLM agent (Claude, tool calling, 15 tools)
   ▲            │              ├─ controller: config, clock, queue (HTTP)
   │            │              ├─ Open-Meteo: radiation, temperature, cloud
   │            │              ├─ tariff + emission factor (EMRC, MoEnv)
   │            │              ├─ SQLite: orders, plans, events
   │            │              ├─ scheduler: greedy + OR-Tools CP-SAT
   │            │              └─ reports: CSV + PDF (fpdf2)
   │            │  Approve button
   │            ├─ POST /approve/<id> + X-Manager-Key
   │            └─ POST /schedule    + approval + exact plan
   │                      ▼
   │      Simulated controller ─► queue ─► /tick ─► command log
   └── monitor: watches the latest approved plan; a 10%+ solar drop on its
       unstarted jobs (weather event or new forecast) sends a 3-row notice
```

| Tool | Role |
|---|---|
| Open-Meteo API | Real hourly radiation, temperature, cloud cover for Irbid; PV = radiation/1000 × 80 kW × 0.8 |
| OR-Tools CP-SAT | Minimises grid cost (plus a small penalty per grid kWh, so solar comes first) under deadlines, one order per machine-hour, max machines per order |
| SQLite | Orders, plans, approvals, events |
| Flask controller | Simulated factory PLC: validates approvals, queues jobs, logs QUEUE/START/FINISH/CANCEL |
| python-telegram-bot | Manager chat and Approve/Reject/Alternatives buttons |
| fpdf2 | Plan and monthly PDF reports |

The agent chooses its next tool from what it finds: it gathers orders,
forecast, and tariff; runs the scheduler; classifies each order (A on time on
solar, B on time with grid, C late); on class C or high cost compares
alternatives (two machines, priority first, extended shift, deliver late);
then sends the approval card. Every number comes from a tool; `propose_plan`
stores only the plan Python computed. The bot remembers the last 20 chat
messages (follow-ups such as "propose the second option" work; `/new` starts
over) and reacts within 30 s to factory-side changes (weather events, reset).
A solar drop of 10% or more on the latest approved plan's unstarted jobs sends a
notice with three rows computed in Python: the old plan, staying on it, and
the best new plan. The notice proposes nothing. If the manager asks, the card
is shown as a draft, and the plan is created only when Approve is pressed.

## 3. LLM used and why

`claude-haiku-5-5` (Anthropic), set by `ANTHROPIC_MODEL` in `.env`.

- **The model does not compute.** The scheduler and the cost maths are plain
  Python and OR-Tools, so the model only needs to pick tools and explain
  results. A small model is enough.
- **Reliable tool calling.** In live runs it called the right tools and copied
  every number exactly, in English and Arabic.
- **Cost and speed.** $0.10 per million input tokens and $0.50 per million
  output tokens, about 20 times cheaper than Sonnet 5.5, with fast replies in
  chat.
- Any larger Claude model works by changing one line in `.env`.

## 4. Human approval point

The card in Telegram shows: the option and why, each order's machine and hours,
solar/grid kWh, cost (JOD), CO₂, deadline class, impact on other orders,
risks, and (for a re-plan) which old plan it replaces.

| Actor | Can | Cannot |
|---|---|---|
| Agent | read, plan, propose, report | approve, schedule, start a machine, read `MANAGER_KEY` |
| Bot | create an approval after the manager presses Approve | approve on its own |
| Controller | queue an approved plan; withdraw unstarted jobs of a replaced plan | accept a plan without a valid approval |

Each approval is tied to one `plan_id` and works once (replay 409, mismatch
400, missing approval or key 403). `/schedule` is all-or-nothing.

## 5. Results (simulation)

Batch 1 (8 orders, 5,000 units), start 13 Dec 2026 08:00, real forecast,
medium-industry tariff:

| Plan | Grid kWh | Cost (JOD) | CO₂ (kg) | On time |
|---|---:|---:|---:|---:|
| Baseline: earliest start | 692.54 | 45.322 | 317.52 | 8/8 |
| SolarFlow main plan (OR-Tools) | 336.03 | 20.372 | 154.06 | 8/8 |
| Alternative: two machines | 306.40 | 18.608 | 140.49 | 8/8 |

Same orders, forecast, and accounting in every row; the saving comes only from
when and where jobs run. 992 automated checks pass (`src/test_*.py`).

## 6. Estimated monthly operating cost

Assumption: 300 manager requests a month (10 a day), about 80,000 input and
3,000 output tokens each (several tool calls per request, each carrying the
last 20 chat messages).

| Item | Per month |
|---|---:|
| Claude Haiku 5.5: 24 M input × $0.10 + 0.9 M output × $0.50 | ≈ $3 |
| Small cloud server for bot + controller | ≈ $5 |
| Open-Meteo, Telegram, OR-Tools, SQLite | $0 (free / open source) |
| **Total** | **≈ $8** |

With Claude Sonnet 5.5 instead, the LLM line would be about $57. A commercial
deployment also needs a paid Open-Meteo plan.

## 7. Done and not done

**Done:** proposal steps 1–9 end to end: chat ordering (add, change, or cancel,
including batches cancelled in one replacement plan, also after approval),
real forecast, OR-Tools
plan, A/B/C classes, alternatives, approval in Telegram, simulated execution
with command log, hourly monitoring and re-plan, instant reaction to
weather changes, chat memory, monthly CSV + PDF report.

**Not done:** the factory and orders are synthetic; the PV model is a single
linear conversion; the "actual" solar in monitoring is the simulated factory
meter (always the forecast plus any simulated weather event; there is no manual override), not a real PV meter; CP-SAT stops at a time limit (best found, not a proven optimum);
the controller keeps state in memory; no battery or grid export; no real
equipment is connected.
