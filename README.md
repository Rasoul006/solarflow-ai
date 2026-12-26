# SolarFlow AI

An AI agent that plans a small factory's production around **real solar
forecasts** and the **official electricity tariff**. The manager writes in
plain language (Telegram or a terminal chat, English or Arabic); the agent
plans all orders together with **OR-Tools**, shows cost and CO₂, and **nothing
runs until the manager approves**.

RoboCraft 2.0.0 · Green Economy & Energy track · Team 3lBaraka

> **Simulation notice.** The factory, machines, and orders are synthetic. The
> solar forecast (Open-Meteo), tariff (EMRC, Jordan), and CO₂ factor (Jordan
> Ministry of Environment) are real published data. All cost, energy, and CO₂
> figures are **simulation outputs**.

## What the manager can do

- Add orders by a free name (for example a customer's name); the bot never
  shows internal order numbers. Earliest start, fixed start, and lock an order.
- Edit an order before it starts, or add units after it started.
- Report a machine breakdown or maintenance: the agent plans without that
  machine, and offers a better plan when it works again.
- Reject a plan with a reason (fixed deadline, fixed start, sudden change,
  other) and get a new plan that respects it.
- Ask "where is order X?", "why is it planned there?", and "what if…?"
  (planned without saving anything).
- Get the PDF report as a file in Telegram (Arabic or English).
- Automatic messages: an order finished, an order at risk, a morning summary,
  machine stops made on the dashboard.
- Cards and messages follow the manager's language and use 12-hour AM/PM times.

The bot and its cards speak of the factory as a working factory; this
document, the technical description, and the videos state clearly that the
factory is a simulation. If asked directly, the bot answers honestly.

## Requirements

- Python 3.10 or newer (tested on Python 3.12), and internet access
- The libraries in `requirements.txt` (exact tested versions; installed in the steps below)
- An Anthropic API key
- Only for the Telegram bot: a bot token from [@BotFather](https://t.me/BotFather)

## Run (one command, no Telegram)

```bash
git clone https://github.com/Rasoul006/solarflow-ai.git
cd solarflow-ai
python -m venv venv
# Windows: venv\Scripts\activate    macOS/Linux: source venv/bin/activate
# (on macOS/Linux use python3 if python is not found)
pip install -r requirements.txt
```

Create a file named `.env` in the project folder with one line:

```text
ANTHROPIC_API_KEY=your-key-here
```

Then run:

```bash
python src/cli.py
```

This starts the simulated factory, loads 8 sample orders, fetches the real
solar forecast, and opens a chat. Watch the factory at
<http://127.0.0.1:5000/dashboard>. Options: `--batch 2` / `--batch 3` (other
orders), `--keep` (keep the last run's data), `--port 5001` (if port 5000 is
busy; on macOS it is often taken by AirPlay).

To use Telegram instead, see [docs/RUNNING.md](docs/RUNNING.md).

## Sample case

| Step | You type | What you should see |
|---|---|---|
| 1 | `Plan all active orders` | A plan card: each order's machine and hours, solar kWh, grid kWh, cost (JOD), CO₂ (kg), class A/B/C, risks |
| 2 | (the chat asks `Approve plan PLAN-…? (yes/no)`) | **Human approval point.** Nothing has run yet |
| 3 | `yes` | The controller queues the jobs and confirms |
| 4 | `/tick 16` | The clock moves 16 hours. Machines work only 06:00–20:00, so this reaches the next work day from any start time; jobs start and finish (also on the dashboard) |
| 5 | `/commands` | The controller's log: QUEUE, START, FINISH |

Answer `no` at step 2 and nothing is queued.

Expected numbers for these 8 orders from 13 Dec 2026 08:00 (real forecast of
12 Dec; numbers change with the weather):

| Plan | Grid kWh | Cost (JOD) | CO₂ (kg) | On time |
|---|---:|---:|---:|---:|
| Baseline: earliest start | 692.54 | 45.322 | 317.52 | 8/8 |
| **SolarFlow (OR-Tools)** | **336.03** | **20.372** | **154.06** | 8/8 |

## Sample inputs

English or Arabic:

- `What orders are active?` · `خطط كل الطلبيات`
- `What are the machines doing now?` · `شو عم تعمل الماكينات هلق؟`: live machine status, running jobs, and load/solar/grid kW
- `Add order ORD-21: 300 units by tomorrow 16:00, priority 2`
- `ORD-3 should be 1200 units` · `Cancel ORD-6`: works before and after a plan
  is approved; after approval it becomes a replacement plan that changes the
  order only when you approve it (jobs that already started still finish)
- `Cancel ORD-6 and ORD-7 together`: one call, one replacement plan for both;
  the agent does not build a separate replan for each order
- `Run the baseline plan for comparison` · `Find a cheaper plan`
- `Add order ORD-RUSH: 4000 units by tomorrow 10:00, priority 1`: the order
  cannot meet its deadline (class C), so the agent compares alternatives (two
  machines, priority first, extended shift, deliver late) and recommends one
- `Does the approved plan still hold with the latest forecast?`: re-checks an
  approved plan against the latest forecast. To try it: on the dashboard add a
  simulated weather event (for example solar at 20% for the next two days).
  If the unstarted jobs lose 10% or more of their solar, the bot sends a notice
  comparing the old plan, staying on it, and the best new plan. Reply
  `propose it` to get the card; nothing is queued until you press Approve
- `Give me the monthly report`: writes `reports/monthly-*.csv` and `.pdf`
- An off-topic question: the agent politely declines

The agent remembers the last 40 messages; `/new` starts a fresh conversation.
`/help` lists all chat commands; `/quit` stops.

## Tests

About 1,000 automated checks (the count varies slightly with the solver), no API key needed:
`python src/test_scheduler.py` (and `test_controller`, `test_database`,
`test_agent`, `test_telegram`, `test_cli`, `test_solar`, `test_forecast`,
`test_features`).

## Documents

- [docs/TECHNICAL_DESCRIPTION.md](docs/TECHNICAL_DESCRIPTION.md): architecture, tools, LLM choice, approval point, monthly cost
- [docs/DATA_SOURCES.md](docs/DATA_SOURCES.md): every data source and its category
- [docs/ONLINE.md](docs/ONLINE.md): running everything online on a host such as Railway
- [docs/RUNNING.md](docs/RUNNING.md): Telegram setup, all settings, tests, file map, troubleshooting
