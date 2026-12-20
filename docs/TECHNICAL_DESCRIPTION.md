# SolarFlow AI — Technical Description

RoboCraft 2.0.0 · Green Economy & Energy track · Team 3lBaraka

> Simulation outputs: synthetic factory, real forecast, tariff, and emissions.

## 1. Problem and solution

Factories on Jordan's EMRC time-of-use tariff pay 59–79 fils/kWh (medium
industry) and emit about 0.46 kg CO₂ per grid kWh; rooftop solar is wasted
because production runs "as early as possible". SolarFlow AI schedules all
active orders by deadline, capacity, solar forecast, and tariff. The manager
writes in plain language (Telegram or terminal, English or Arabic); nothing
runs until approval.

## 2. Architecture and tools

```text
Manager ─► Telegram bot ─► LLM agent (Claude, 24 tools)
   │  controller · Open-Meteo · EMRC/MoEnv · SQLite · scheduler · reports
   │  monitor: 10%+ solar drop on unstarted jobs → 3-row notice
   ▼
Approve ─► POST /schedule ─► simulated queue ─► command log
```

| Tool | Role |
|---|---|
| Open-Meteo API | Real hourly radiation, temperature, cloud for Irbid; PV = radiation/1000 × 80 kW × 0.8 |
| OR-Tools CP-SAT | Minimises grid cost (small grid-kWh penalty, solar first) under deadlines, one order per machine-hour, machine limit |
| SQLite | Orders, plans, approvals, events |
| Flask controller | Simulated factory PLC: validates approvals, queues jobs, logs commands |
| python-telegram-bot | Manager chat with Approve/Reject buttons |
| fpdf2 | Plan and monthly PDF reports |

The agent gathers orders, forecast, and tariff, runs the scheduler, classes each
order A/B/C (on time on solar / on time with grid / late), compares alternatives
on class C or high cost (two machines, priority first, extended shift, deliver
late), and sends the approval card. Every number comes from a tool;
`propose_plan` stores only Python's result. On a 10%+ solar drop on the latest
approved plan's unstarted jobs the bot sends a 3-row notice (old plan, stay,
new plan) without proposing anything; a card is created only on request and
queued only on Approve.

Orders carry the manager's own names (internal IDs never reach the manager),
an optional earliest or fixed start, and a lock. Machine stops are recorded
in the controller; the agent re-plans around them and offers a better plan
after the repair. A rejection asks for the reason and the agent proposes a
plan that respects it. Status, "why", and "what if" questions are answered
from tool results; "what if" saves nothing. The bot sends PDF reports as
files and sends automatic messages (order done, at risk, morning summary,
dashboard machine stops), all written by Python, not the model. Cards follow
the manager's language with 12-hour times. The bot never labels the factory a
simulation in chat; this document and the videos do, and the bot answers
honestly when asked directly.

## 3. LLM used and why

`claude-haiku-5-5` (Anthropic), set by `ANTHROPIC_MODEL`. The model does not
compute: scheduling and cost maths are Python and OR-Tools, so it only picks
tools and explains results. It called tools reliably and costs $0.10 in / $0.50
out per million tokens (about 20 times cheaper than Sonnet 5.5).

## 4. Human approval point

The card shows the option and why, each order's machine and hours, solar/grid
kWh, cost (JOD), CO₂, deadline class, impact on other orders, risks, and which
plan it replaces. The agent cannot approve or schedule; the bot creates an
approval only after the manager presses Approve; the controller accepts only a
valid, unused approval for that exact plan; `/schedule` is all-or-nothing.

## 5. Results (simulation)

Batch 1 (8 orders, 5,000 units), 13 Dec 2026 08:00, real forecast,
medium-industry tariff:

| Plan | Grid kWh | Cost (JOD) | CO₂ (kg) | On time |
|---|---:|---:|---:|---:|
| Baseline: earliest start | 692.54 | 45.322 | 317.52 | 8/8 |
| SolarFlow main plan (OR-Tools) | 336.03 | 20.372 | 154.06 | 8/8 |
| Alternative: two machines | 306.40 | 18.608 | 140.49 | 8/8 |

Same inputs; the saving comes only from when and where jobs run.
About 1,000 automated checks pass (`src/test_*.py`).

## 6. Estimated monthly operating cost

300 requests/month (10/day), ~80k input and 3k output tokens each, each
carrying the last 20 messages:

| Item | Per month |
|---|---:|
| Claude Haiku 5.5: 24 M input × $0.10 + 0.9 M output × $0.50 | ≈ $3 |
| Small cloud server for bot + controller | ≈ $5 |
| Open-Meteo, Telegram, OR-Tools, SQLite | $0 |
| **Total** | **≈ $8** |

## 7. Done and not done

**Done:** steps 1–9 end to end: chat ordering (including one replacement plan
for a batch), real forecast, OR-Tools plan, A/B/C classes, alternatives,
Telegram approval, simulated execution, hourly monitoring and re-plan,
weather-change reaction, monthly CSV + PDF report.

**Not done:** synthetic factory and orders; one linear PV model; simulated
"actual" solar; CP-SAT time-limited; in-memory controller; no battery, export,
or real equipment.
