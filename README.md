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

## Requirements

- Python 3.10 or newer (tested on Python 3.12), and internet access
- The libraries in `requirements.txt` (exact tested versions; installed in step 2)
- An Anthropic API key
- A Telegram account and a bot token (step 1)

## Run with Telegram

**1. Create your bot (one time).** In Telegram, open
[@BotFather](https://t.me/BotFather), send `/newbot`, choose a name and a
username ending in `bot`, and copy the token it sends you.
Optional: send any message to [@userinfobot](https://t.me/userinfobot) to get
your numeric user ID.

**2. Install.**

```bash
git clone https://github.com/Rasoul006/solarflow-ai.git
cd solarflow-ai
python -m venv venv
# Windows: venv\Scripts\activate    macOS/Linux: source venv/bin/activate
# (on macOS/Linux use python3 if python is not found)
pip install -r requirements.txt
```

**3. Settings.** Copy `.env.example` to `.env` (Windows: `copy .env.example .env`,
macOS/Linux: `cp .env.example .env`) and fill in:

```text
ANTHROPIC_API_KEY=your-anthropic-key
TELEGRAM_BOT_TOKEN=the-token-from-botfather
MANAGER_KEY=any-long-random-text
MANAGER_USER_ID=your-user-id
```

`MANAGER_USER_ID` is optional: with it, only you can approve and forecast
alerts reach you. Leave the other lines as they are. To generate a
`MANAGER_KEY`:
`python -c "import secrets; print(secrets.token_urlsafe(32))"`.

**4. Start.** Open three terminals in the project folder, activate the venv in
each, and run one command in each:

```bash
# Terminal 1: the simulated factory controller (keep it running)
flask --app src/controller run

# Terminal 2: load the 8 sample orders (deadlines move to the coming days)
python src/seed.py --start now

# Terminal 3: the Telegram bot (keep it running)
python src/telegram_bot.py
```

Then open the factory dashboard at <http://127.0.0.1:5000/dashboard>. It loads
the real solar forecast and shows the machines, the meter, and the clock.

## Sample case (Telegram)

| Step | You do | What you should see |
|---|---|---|
| 1 | Open your bot and send `/start` | A welcome message with examples and the order priorities |
| 2 | Send `Plan all active orders` | The agent's answer and a plan card: each order's machine and hours, solar kWh, grid kWh, cost (JOD), CO₂ (kg), class A/B/C, risks, and the saving against the baseline |
| 3 | Look at the **Approve / Reject** buttons under the card | **Human approval point.** Nothing has run yet |
| 4 | Press **Approve** | The controller queues the jobs and the bot confirms |
| 5 | On the dashboard, use **Go to date and time** to move the clock to the next day | Machines start and finish their jobs; the meter shows load, solar, and grid |

Press **Reject** at step 4 and nothing is queued.

Expected numbers for these 8 orders from 13 Dec 2026 08:00 (real forecast of
12 Dec; numbers change with the weather):

| Plan | Grid kWh | Cost (JOD) | CO₂ (kg) | On time |
|---|---:|---:|---:|---:|
| Baseline: earliest start | 692.54 | 45.322 | 317.52 | 8/8 |
| **SolarFlow (OR-Tools)** | **336.03** | **20.372** | **154.06** | 8/8 |

## Extra: run without Telegram (terminal chat)

If you do not have a Telegram bot, the same agent runs in a terminal chat with
one command. After steps 2–3 above (only `ANTHROPIC_API_KEY` is needed):

```bash
python src/cli.py
```

This starts the controller, loads the 8 sample orders, and opens a chat. Type
`Plan all active orders`, answer `yes` to the approval question, then
`/tick 16` to move to the next work day and `/commands` to see the
controller's log (QUEUE, START, FINISH). Options: `--batch 2` / `--batch 3`
(other orders), `--keep` (keep the last run's data), `--port 5001` (if port
5000 is busy; on macOS it is often taken by AirPlay).

More settings, fixed-date runs, and troubleshooting:
[docs/RUNNING.md](docs/RUNNING.md).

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

The agent remembers the last 20 messages; `/new` starts a fresh conversation.
In the terminal chat, `/help` lists all commands and `/quit` stops.

## Tests

About 1,000 automated checks (the count varies slightly with the solver), no API key needed:
`python src/test_scheduler.py` (and `test_controller`, `test_database`,
`test_agent`, `test_telegram`, `test_cli`, `test_solar`, `test_forecast`).

## Documents

- [docs/TECHNICAL_DESCRIPTION.md](docs/TECHNICAL_DESCRIPTION.md): architecture, tools, LLM choice, approval point, monthly cost
- [docs/DATA_SOURCES.md](docs/DATA_SOURCES.md): every data source and its category
- [docs/RUNNING.md](docs/RUNNING.md): Telegram setup, all settings, tests, file map, troubleshooting
