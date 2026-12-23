"""Run all of SolarFlow as one online service: factory, dashboard, and bot.

    python src/serve.py

Made for a host that runs one container with a small disk (see ``Dockerfile``
and docs/ONLINE.md), and works the same on a laptop. It checks the settings,
turns on the options that only matter online (dashboard password, a clock
that follows real time, state kept across restarts), then starts the
controller and the Telegram bot. If either one stops, everything stops with
an error, so the host can restart it.
"""

from __future__ import annotations

import os
import secrets
import signal
import subprocess
import sys
import time
from pathlib import Path

import requests
from dotenv import load_dotenv

SRC_DIR = Path(__file__).resolve().parent
ROOT_DIR = SRC_DIR.parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

REQUIRED = {
    "ANTHROPIC_API_KEY": "your Anthropic API key",
    "TELEGRAM_BOT_TOKEN": "the bot token from @BotFather",
    "MANAGER_USER_ID": "your numeric Telegram user ID; only this person can use the bot",
    "DASHBOARD_PASSWORD": "the password for changes on the public dashboard",
}
MIN_PASSWORD = 10


def prepare(env: dict) -> list[str]:
    """Fill in the online defaults in ``env``. Returns what is missing or wrong."""
    problems = [
        f"{name} is missing: {what}" for name, what in REQUIRED.items() if not env.get(name, "").strip()
    ]
    user_id = env.get("MANAGER_USER_ID", "").strip()
    if user_id and not user_id.isdigit():
        problems.append("MANAGER_USER_ID must be digits only")
    password = env.get("DASHBOARD_PASSWORD", "").strip()
    if password and len(password) < MIN_PASSWORD:
        problems.append(f"DASHBOARD_PASSWORD needs at least {MIN_PASSWORD} characters; the page is public")

    def default(name: str, value: str) -> None:
        if not env.get(name, "").strip():
            env[name] = value

    data_dir = env.get("DATA_DIR", "").strip() or str(ROOT_DIR / "data")
    default("PORT", "5000")
    default("TZ", "Asia/Amman")
    default("ANTHROPIC_MODEL", "claude-haiku-5-5")
    default("SOLARFLOW_DB", str(Path(data_dir) / "online.db"))
    default("FACTORY_STATE_FILE", str(Path(data_dir) / "factory_state.json"))
    default("REAL_CLOCK", "1")
    # Shared by the two processes started here, so a new one per start is fine.
    default("MANAGER_KEY", secrets.token_urlsafe(32))
    # The bot always talks to the controller started here.
    env["FACTORY_URL"] = f"http://127.0.0.1:{env['PORT']}"
    if env.get("RAILWAY_PUBLIC_DOMAIN", "").strip():
        default("DASHBOARD_URL", f"https://{env['RAILWAY_PUBLIC_DOMAIN'].strip()}/dashboard")
    return problems


def run_controller() -> None:
    """Child process: the factory controller on a production web server."""
    from waitress import serve

    from controller import app

    serve(app, host="0.0.0.0", port=int(os.environ["PORT"]), threads=8)


def wait_for_controller(process: subprocess.Popen, seconds: float = 60) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and process.poll() is None:
        try:
            if requests.get(f"{os.environ['FACTORY_URL']}/clock", timeout=2).status_code == 200:
                return True
        except requests.exceptions.RequestException:
            pass
        time.sleep(0.5)
    return False


def stop_all(processes: list[subprocess.Popen]) -> None:
    for process in processes:
        if process.poll() is None:
            process.terminate()
    for process in processes:
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()


def main() -> int:
    load_dotenv()
    problems = prepare(os.environ)
    if problems:
        print("SolarFlow cannot start. Fix these settings:", *problems, sep="\n- ", flush=True)
        return 1
    if hasattr(time, "tzset"):
        time.tzset()

    import seed

    if not Path(os.environ["SOLARFLOW_DB"]).exists():
        seed.seed_orders(start="now", verbose=False)
        print("First start: sample orders added.", flush=True)

    def on_signal(*_):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, on_signal)
    processes: list[subprocess.Popen] = []
    try:
        controller = subprocess.Popen([sys.executable, __file__, "controller"], cwd=ROOT_DIR)
        processes.append(controller)
        if not wait_for_controller(controller):
            print("The factory controller did not start.", flush=True)
            return 1
        requests.post(f"{os.environ['FACTORY_URL']}/solar/sync", timeout=60)
        bot = subprocess.Popen([sys.executable, str(SRC_DIR / "telegram_bot.py")], cwd=ROOT_DIR)
        processes.append(bot)
        print(f"SolarFlow is running on port {os.environ['PORT']}.", flush=True)
        while all(process.poll() is None for process in processes):
            time.sleep(1)
        print("A part of SolarFlow stopped; stopping the rest.", flush=True)
        return 1
    except KeyboardInterrupt:
        return 0
    finally:
        stop_all(processes)


if __name__ == "__main__":
    if sys.argv[1:] == ["controller"]:
        run_controller()
    else:
        sys.exit(main())
