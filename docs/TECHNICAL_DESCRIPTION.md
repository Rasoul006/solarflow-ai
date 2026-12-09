# SolarFlow AI — Technical Description

RoboCraft 2.0.0 · Green Economy & Energy track · Local prototype

> All cost, energy, and CO₂ figures below are **simulation outputs** from a
> synthetic factory using real forecast, tariff, and emission data.

## 1. Problem

Small factories in Jordan pay time-of-use electricity prices (59–79 fils/kWh)
and every grid kWh emits about 0.46 kg CO₂. Many have rooftop solar, yet
production is usually scheduled "as early as possible", without looking at the
sun or the tariff. Solar output is wasted at midday while heavy loads run on
grid power in the morning, the afternoon, and expensive evening hours.

## 2. Solution

SolarFlow AI is an AI production planner the manager talks to in Telegram. It
schedules orders so machines run on solar first and cheap grid hours second,
without missing deadlines. It reports cost and CO₂ against a baseline. A human
must approve every plan before any machine starts, and the factory controller
enforces that rule.

## 3. Architecture

```text
Manager ─► Telegram bot ─► LLM agent (Claude, Anthropic tool calling)
                │              ├─ controller: config, clock, current queue (HTTP)
                │              ├─ Open-Meteo solar forecast (HTTP)
                │              ├─ SQLite: orders, plans, events
                │              └─ scheduler (pure Python)
                │  Approve
                ├─ POST /approve/<id>  + X-Manager-Key
                └─ POST /schedule      + approval + exact plan
                          ▼
             Factory controller (simulated) ─► queue ─► /tick ─► dashboard
```

Five small Python modules talk over real HTTP and SQLite. The controller is a
separate Flask process that stands in for the factory: it keeps machine
queues, a simulated clock, and a load/solar/grid meter.

## 4. The agent and its tools

The agent uses Anthropic tool calling with eight tools: `list_orders`,
`add_order`, `get_factory_config`, `get_clock`, `get_solar_forecast`,
`run_scheduler`, `propose_plan`, and `create_report`. Every fact comes from a
tool: the system prompt forbids invented numbers and arithmetic. The loop is
capped at eight model calls and returns an honest error when a tool or the
model fails; it never falls back to a sample plan.

Two design choices keep the numbers trustworthy:

- **Python computes everything.** Energy, cost, and CO₂ come only from the
  scheduler.
- **The approved plan is the computed plan.** `propose_plan` stores the plan
  `run_scheduler` produced in the same request. The model cannot pass in a
  plan or change its numbers.

## 5. Scheduler

`build_plan()` is deterministic and has no network or LLM calls. Orders are
sorted by deadline, then priority. For each order it reserves contiguous
machine-hours inside 06:00–20:00, never overlapping a machine or the jobs
already queued in the controller. Among the free blocks that still meet the
deadline, it picks the one with the **lowest estimated grid cost per unit
produced**. That estimate counts solar already used by other machines in the
same hour and charges a wasted partial last hour. Ties go to less energy per
unit, so spare solar stays available for later orders. Long orders split
across machines and days. If an order cannot meet its deadline, it is listed
as infeasible with the earliest possible finish and the reason; it is never
silently dropped.

**Energy accounting (same for both strategies).** For each hour, solar used =
min(forecast, total load), shared in proportion to machine power. The rest is
grid. Cost = grid kWh × hourly tariff; CO₂ = grid kWh × 0.4585. There is no
battery and no export.

## 6. Human approval boundary

| Actor | Can | Cannot |
|---|---|---|
| Agent | read data, plan, propose | approve, schedule, start a machine, read `MANAGER_KEY` |
| Bot | create an approval after the manager clicks Approve | approve on its own |
| Controller | validate and queue an approved plan | accept a plan without a valid approval |

The approval ID is created only when the manager presses **Approve** (an
optional `MANAGER_USER_ID` limits this to one Telegram account). The bot
registers it with `X-Manager-Key`, a secret shared only between the bot and
the controller. Each approval is bound to one `plan_id` and works once: a
replay returns 409, a plan mismatch 400, and a missing approval or key 403.
`POST /schedule` is all-or-nothing. If any job fails validation (past start,
outside work hours, overlap, invalid units), nothing is queued and the
approval stays unused. On any failure the bot says plainly that nothing was
started.

## 7. Data

- **Solar:** Open-Meteo hourly shortwave radiation for Irbid (32.55 N,
  35.85 E), converted to an 80 kW-peak array with a 0.8 loss factor. It is
  cached for 3 hours, and zero solar is the labelled fallback.
- **Tariff:** EMRC medium-industry time-of-use tariff (July 2024).
- **Emissions:** 0.4585 kg CO₂/kWh, Jordan Ministry of Environment.
- **Synthetic:** the factory (4 machines, 8–15 kW), its orders, and machine
  execution.

Details: `docs/DATA_SOURCES.md`.

## 8. Results (simulation)

Eight sample orders (5,000 units), demo date 16 December 2026, real forecast
fetched 9 December 2026:

| | Solar kWh | Grid kWh | Cost (JOD) | CO₂ (kg) | On time |
|---|---:|---:|---:|---:|---:|
| Baseline: earliest start | 241.12 | 805.88 | 52.400 | 369.49 | 8 / 8 |
| SolarFlow | 707.33 | 326.67 | 20.956 | 149.77 | 8 / 8 |
| Change | ×2.9 | −59% | −60% | −59% | same |

The same orders, forecast, tariff, and accounting are used for both. The
saving comes only from *when* and *where* jobs run.

## 9. Verification

There are 310 automated checks in six plain-Python test scripts: scheduler,
controller, database, agent (scripted fake LLM client), Telegram flow (stub
HTTP), and solar. A real end-to-end run used a live controller over HTTP:
seed, plan, approve, queue, and tick until every job finished on time. It also
confirmed that a second plan is queued around the first, a request without
approval gets 403, and a second click on Approve changes nothing. Test
doubles exist only inside the tests.

## 10. Limitations and next steps

The factory and orders are synthetic, and the PV model is a single linear
conversion. The planner is greedy, not a proven optimum. Plans are not
re-optimised when the forecast changes, and the controller keeps its state
in memory. Next steps: connect real meter data, add a battery model, re-plan
on forecast updates, and run a pilot with a real factory.
