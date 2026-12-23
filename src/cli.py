"""One-command terminal demo for SolarFlow AI. No Telegram needed.

Run from the project root::

    python src/cli.py

It starts the factory controller (unless one is already running), loads the
sample orders into a fresh demo database, sets the simulated clock to the
real current hour (deadlines move to the coming days), syncs the real solar
forecast, and opens a chat with the real
agent. When the agent proposes a plan you see its card and answer yes or
no: that is the human approval point, enforced by the controller.

Only ``ANTHROPIC_API_KEY`` is required in ``.env``. ``ANTHROPIC_MODEL``
defaults to ``claude-haiku-5-5``. If ``MANAGER_KEY`` is not set, a random key
is made for this session and shared only with the controller started here.

Options: ``--start 2026-12-16T08:00`` (a fixed demo clock instead of now), ``--port 5000``,
``--keep`` (keep the demo database from the last run).
"""

from __future__ import annotations

import argparse
import os
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

import requests
from dotenv import load_dotenv

SRC_DIR = Path(__file__).resolve().parent
ROOT_DIR = SRC_DIR.parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import approval
import texts
import database
import seed
import forecast_watch
from agent import ask_agent, forget_conversation, monitor_approved_plans  # The real agent; there is no fallback.

DEFAULT_MODEL = "claude-haiku-5-5"
DEFAULT_START = "now"
DEMO_DB = ROOT_DIR / "data" / "demo.db"
HTTP_TIMEOUT = 10.0
YES = {"y", "yes", "approve", "نعم", "اي", "أي", "ايه", "موافق"}
NO = {"n", "no", "reject", "لا", "رفض"}

HELP = """Type a request in plain language (English or Arabic), for example:
  What orders are active?
  Plan all active orders
  ORD-3 should be 1200 units
  Cancel ORD-6
  Run the baseline plan for comparison
  Find a cheaper plan          (tries the alternatives)
  Does the approved plan still hold?
  Write the monthly report     (CSV and PDF in reports/)

{priorities}

Commands:
  /tick [hours]   advance the simulated clock (default 1 hour)
  /schedule       show each machine's queue
  /history        show finished jobs
  /commands       show the controller's operating-command log
  /monitor        re-check the latest approved plan against the latest forecast
  /new            start a new conversation (the agent remembers the last messages)
  /dashboard      show the dashboard address
  /help           show this help
  /quit           stop (also stops the controller started here)
"""


class SetupError(Exception):
    """A configuration problem the person can fix; shown without a traceback."""


def prepare_environment(env: dict | None = None) -> dict:
    """Fill in defaults and check what the demo needs. Returns notes to print."""
    env = os.environ if env is None else env
    notes = {}
    if not env.get("ANTHROPIC_API_KEY", "").strip():
        raise SetupError(
            "ANTHROPIC_API_KEY is missing. Copy .env.example to .env, put your "
            "Anthropic API key in it, save the file, and run again."
        )
    if not env.get("ANTHROPIC_MODEL", "").strip():
        env["ANTHROPIC_MODEL"] = DEFAULT_MODEL
        notes["model"] = f"ANTHROPIC_MODEL not set; using {DEFAULT_MODEL}"
    if not env.get("MANAGER_KEY", "").strip():
        env["MANAGER_KEY"] = secrets.token_urlsafe(32)
        notes["manager_key"] = "generated"
    if not env.get("SOLARFLOW_DB", "").strip():
        env["SOLARFLOW_DB"] = str(DEMO_DB)
        notes["demo_db"] = str(DEMO_DB)
    # The terminal demo is local: ignore the online settings in .env. (Empty,
    # not removed, so the controller does not load them from .env again.)
    for name in ("DASHBOARD_PASSWORD", "REAL_CLOCK", "FACTORY_STATE_FILE"):
        env[name] = ""
    return notes


def controller_running(base: str, http: Any = requests) -> bool:
    try:
        return http.get(f"{base}/clock", timeout=2).status_code == 200
    except requests.exceptions.RequestException:
        return False


def start_controller(port: int, log_path: Path) -> subprocess.Popen:
    """Start the Flask controller as a child process and wait until it answers."""
    log = log_path.open("w", encoding="utf-8")
    process = subprocess.Popen(
        [sys.executable, "-m", "flask", "--app", "src/controller", "run", "--port", str(port)],
        cwd=ROOT_DIR,
        env=os.environ.copy(),
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    base = f"http://127.0.0.1:{port}"
    for _ in range(60):
        if process.poll() is not None:
            break
        if controller_running(base):
            return process
        time.sleep(0.25)
    process.terminate()
    log.close()
    tail = log_path.read_text(encoding="utf-8", errors="replace")[-800:]
    raise SetupError(f"The factory controller did not start on port {port}.\n{tail}")


def reset_demo(base: str, start: str, fresh: bool, http: Any = requests, batch: str = "1") -> dict:
    """Seed one batch of sample orders and put the controller on the demo clock."""
    db_path = Path(os.environ["SOLARFLOW_DB"])
    if fresh and db_path.resolve() == DEMO_DB.resolve() and db_path.exists():
        db_path.unlink()  # Only the demo database this script owns.
    seeded = seed.seed_orders(start=start, verbose=False, batch=batch)
    response = http.post(f"{base}/reset", json={"clock": start}, timeout=HTTP_TIMEOUT)
    response.raise_for_status()
    solar = http.post(f"{base}/solar/sync", timeout=30).json()
    return {"seeded": seeded, "solar": solar}


def _machines_line(machines: list[dict]) -> str:
    parts = []
    for machine in machines:
        job = f" {machine['job']}" if machine.get("job") else ""
        parts.append(f"{machine['id']} {machine['status']}{job}")
    return " | ".join(parts)


def run_command(command: str, base: str, write: Callable[[str], None], http: Any) -> bool:
    """Run one /command. Returns False when the person wants to quit."""
    name, _, argument = command.strip().partition(" ")
    name = name.lower()
    try:
        if name in ("/quit", "/exit"):
            return False
        if name == "/help":
            write(HELP.format(priorities=approval.PRIORITY_GUIDE))
        elif name == "/dashboard":
            write(f"Dashboard: {base}/dashboard")
        elif name == "/tick":
            hours = int(argument) if argument.strip() else 1
            body = http.post(f"{base}/tick", json={"hours": hours}, timeout=HTTP_TIMEOUT).json()
            if "error" in body:
                write(f"⚠️ {body['error']}")
                return True
            # Move the solar meter to the new hour, as the dashboard does.
            synced = http.post(f"{base}/solar/sync", timeout=30).json()
            meter = synced.get("meter", body["meter"])
            write(
                f"🕒 Clock: {body['clock']}\n"
                f"Machines: {_machines_line(body['machines'])}\n"
                f"Meter: load {meter['load_kw']} kW, solar {meter['solar_kw']} kW, "
                f"grid {meter['grid_kw']} kW"
            )
            finished = body.get("history", [])[-3:]
            if finished:
                write("Last finished: " + ", ".join(
                    f"{item['order_id']} on {item['machine_id']} at {item['finished_at']}"
                    for item in finished
                ))
        elif name == "/schedule":
            body = http.get(f"{base}/schedule", timeout=HTTP_TIMEOUT).json()
            write(f"🕒 Clock: {body['clock']}")
            for machine in body["machines"]:
                queue = machine["queue"]
                if not queue:
                    nxt = ""
                elif machine["status"] == "running":
                    nxt = f", now {queue[0]['order_id']} (started {queue[0]['start_at']})"
                else:
                    nxt = f", next {queue[0]['order_id']} at {queue[0]['start_at']}"
                write(f"{machine['id']}: {machine['status']}, {len(queue)} job(s) queued{nxt}")
        elif name == "/commands":
            items = http.get(f"{base}/commands?limit=15", timeout=HTTP_TIMEOUT).json()["commands"]
            if not items:
                write("No operating commands yet. Approve a plan first.")
            for item in items:
                write(
                    f"{item['at']} {item['command']:<6} {item['machine_id']} {item['order_id']} "
                    f"{item['units']}u {item['start_at'][11:]}-{item['end_at'][11:]} ({item.get('plan_id') or '-'})"
                )
        elif name == "/history":
            items = http.get(f"{base}/history", timeout=HTTP_TIMEOUT).json()["history"]
            if not items:
                write("No finished jobs yet. Approve a plan, then use /tick.")
            for item in items:
                write(f"{item['order_id']} on {item['machine_id']} finished {item['finished_at']}")
        else:
            write(f"Unknown command {name}. Type /help.")
    except ValueError:
        write("Usage: /tick 3")
    except requests.exceptions.RequestException as error:
        write(f"⚠️ The factory controller is unreachable ({type(error).__name__}).")
    return True


def ask_decision(plan_id: str, read: Callable[[str], str], write: Callable[[str], None]) -> bool:
    """The human approval point. Only an explicit yes approves."""
    while True:
        try:
            answer = read("Approve this plan? (yes/no): ").strip().lower()
        except EOFError:
            return False
        if answer in YES:
            return True
        if answer in NO:
            return False
        write("Please answer yes or no. Nothing runs until you approve.")


def ask_reason(plan_id: str, last_text: str, read: Callable[[str], str],
               write: Callable[[str], None]) -> str | None:
    """Why was the plan rejected? Returns the message for the agent, or None to skip."""
    lang = texts.language_of(last_text)
    write(texts.REASON_QUESTION[lang])
    codes = list(texts.REJECT_REASONS)
    for number, code in enumerate(codes, 1):
        write(f"  {number}) {texts.REJECT_REASONS[code][lang]}")
    try:
        answer = read("1-4 (Enter = skip): ").strip()
    except EOFError:
        return None
    if not answer:
        return None
    if answer.startswith("/"):
        return answer  # A chat command such as /quit runs next, as typed.
    if answer.isdigit() and 1 <= int(answer) <= len(codes):
        code, free = codes[int(answer) - 1], None
        if code == "other":
            try:
                free = read(texts.REASON_ASK_TEXT[lang] + " ").strip()
            except EOFError:
                return None
            if not free:
                return None
    else:
        code, free = "other", answer  # They typed the reason directly.
    approval.record_reject_reason(plan_id, code, free)
    return texts.reason_for_agent(plan_id, code, lang, free)


def run_chat(
    base: str,
    read: Callable[[str], str] = input,
    write: Callable[[str], None] = print,
    agent: Callable[..., dict] = ask_agent,
    http: Any = requests,
    monitor: Callable[..., list] = monitor_approved_plans,
    notice: Callable[..., str] = forecast_watch.write_notice,
) -> None:
    """The chat loop. ``agent``, ``http``, ``monitor`` and ``notice`` are injectable for the tests."""
    alerted: set[str] = set()
    queued: str | None = None  # A rejection reason the agent answers next.
    while True:
        if queued is not None:
            text, queued = queued, None
        else:
            try:
                text = read("\nyou> ").strip()
            except (EOFError, KeyboardInterrupt):
                write("")
                return
        if not text:
            continue
        if text.lower() == "/new":
            forget_conversation(0)
            write("New conversation. Earlier messages are forgotten.")
            continue
        if text.lower() == "/monitor":
            write("… checking approved plans against the latest forecast")
            try:
                alerts = monitor(None, alerted)
            except Exception as error:
                write(f"⚠️ The check could not run ({type(error).__name__}: {error}).")
                continue
            if not alerts:
                write("No significant forecast change for the approved plans.")
            for alert in alerts:
                # A comparison notice only: no plan card until the manager asks.
                if alert.get("report") is not None:
                    text = notice(0, alert["report"])
                else:
                    text = alert["message"]
                write("\n" + approval.plain_text(text))
            continue
        if text.startswith("/"):
            if not run_command(text, base, write, http):
                return
            continue

        write("… thinking")
        try:
            result = agent(0, text)
        except Exception as error:  # A missing key or model, for example.
            write(f"⚠️ The agent could not run ({type(error).__name__}: {error}). Nothing was scheduled.")
            continue

        lang = texts.language_of(text)
        write("\nSolarFlow> " + approval.plain_text(result.get("reply") or "(no reply)"))
        for path in result.get("files") or []:
            write(("📎 التقرير: " if lang == "ar" else "📎 Report: ") + str(path))
        draft_id = result.get("pending_draft_id")
        if draft_id:
            draft = database.get_draft(draft_id)
            if draft is None:
                write(f"⚠️ Draft {draft_id} could not be loaded. Nothing was scheduled.")
                continue
            write("\n" + approval.format_draft_card(draft, lang=lang))
            if ask_decision(draft_id, read, write):
                write(approval.approve_draft(draft_id, http=http, lang=lang))
            else:
                write(approval.reject_draft(draft_id, lang))
            continue
        plan_id = result.get("pending_plan_id")
        if not plan_id:
            continue
        plan = database.get_plan(plan_id)
        if plan is None:
            write(f"⚠️ Plan {plan_id} could not be loaded. Nothing was scheduled.")
            continue

        write("\n" + approval.format_plan_card(plan_id, plan, lang=lang))
        if ask_decision(plan_id, read, write):
            write(approval.approve_plan(plan_id, http=http, lang=lang))
            write("Use /tick 3 to advance time, /schedule to see the queues.")
        else:
            outcome = approval.reject_plan(plan_id, lang)
            write(outcome)
            if outcome.startswith("❌"):
                queued = ask_reason(plan_id, text, read, write)


def _utf8_console() -> None:
    """Print emoji and Arabic on Windows consoles instead of crashing."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    # Typed console input is already Unicode; piped input arrives as bytes in
    # the legacy code page on Windows unless it is read as UTF-8.
    if not sys.stdin.isatty():
        try:
            sys.stdin.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def main(argv: list[str] | None = None) -> int:
    _utf8_console()
    parser = argparse.ArgumentParser(description="SolarFlow AI terminal demo (no Telegram needed).")
    parser.add_argument("--start", default=DEFAULT_START, help="now (default) or a fixed clock such as 2026-12-16T08:00")
    parser.add_argument("--port", type=int, default=5000, help="controller port")
    parser.add_argument("--keep", action="store_true", help="keep the demo database from the last run")
    parser.add_argument("--batch", default="1", help="sample order batch: 1 (default), 2, 3, or all")
    args = parser.parse_args(argv)

    load_dotenv(ROOT_DIR / ".env")
    process = None
    try:
        notes = prepare_environment()
        base = f"http://127.0.0.1:{args.port}"
        os.environ["FACTORY_URL"] = base  # approval.py sends decisions here.

        if controller_running(base):
            if notes.get("manager_key") == "generated":
                raise SetupError(
                    f"A factory controller is already running at {base}, but MANAGER_KEY "
                    "is not in .env, so approvals would be refused. Stop that controller "
                    "(or use --port 5001), or put its MANAGER_KEY in .env."
                )
            print(f"Using the factory controller already running at {base}.")
        else:
            log_path = Path(tempfile.gettempdir()) / "solarflow-controller.log"
            print(f"Starting the factory controller on {base} …")
            process = start_controller(args.port, log_path)

        start = seed.resolve_start(args.start).strftime("%Y-%m-%dT%H:%M")
        print("Loading sample orders and setting the demo clock …")
        demo = reset_demo(base, start, fresh=not args.keep, batch=args.batch)
        inserted = len(demo["seeded"]["inserted"])
        source = demo["solar"].get("source", "unknown")

        print("\n" + "=" * 64)
        print("SolarFlow AI — terminal chat")
        print("(real Open-Meteo solar forecast, real EMRC tariff)")
        print("=" * 64)
        print(f"Clock: {start} | Orders loaded: {inserted} | Solar forecast: {source}")
        print(f"Model: {os.environ['ANTHROPIC_MODEL']} | Database: {os.environ['SOLARFLOW_DB']}")
        print(f"Dashboard (open in a browser): {base}/dashboard")
        if notes.get("manager_key") == "generated":
            print("MANAGER_KEY: generated for this session only.")
        print("\n" + approval.PRIORITY_GUIDE)
        print("\nTry first:  Plan all active orders   → then answer yes")
        print("Type /help for more examples and commands.\n")
        run_chat(base)
        return 0
    except SetupError as error:
        print(f"\n⚠️ {error}")
        return 1
    except requests.exceptions.RequestException as error:
        print(f"\n⚠️ Could not reach the factory controller ({error}).")
        return 1
    finally:
        if process is not None:
            process.terminate()
            print("Factory controller stopped.")


if __name__ == "__main__":
    sys.exit(main())
