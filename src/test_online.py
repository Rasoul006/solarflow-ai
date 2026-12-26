"""Tests for running online: password, real clock, saved state, private bot.

Run from the project root (no internet or API key needed):

    python src/test_online.py
"""

import asyncio
import base64
import os
import tempfile
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

ONLINE_NAMES = ("DASHBOARD_PASSWORD", "REAL_CLOCK", "FACTORY_STATE_FILE", "MANAGER_USER_ID")
for name in ONLINE_NAMES:
    os.environ[name] = ""  # Empty, so a developer's .env does not leak in.
os.environ["MANAGER_KEY"] = "test-manager-key"

import agent
import cli
import controller
import serve
import telegram_bot

client = controller.app.test_client()
PASSWORD = "sunny-factory-42"


class FakeCurve(list):
    source = "cache"


def fake_curve(day, **_):
    return FakeCurve({"time": f"{day}T{hour:02d}:00", "solar_kw": float(hour)} for hour in range(24))


controller.get_solar_curve = fake_curve


def check(label, condition, detail=""):
    if condition:
        print(f"PASS  {label}")
    else:
        raise AssertionError(f"FAIL  {label}  {detail}")


def basic(password):
    return {"Authorization": "Basic " + base64.b64encode(f"any:{password}".encode()).decode()}


def clock():
    return client.get("/clock").get_json()["clock"]


def test_password():
    check("no password set: changes stay open", client.post("/reset", json={"clock": "now"}).status_code == 200)
    os.environ["DASHBOARD_PASSWORD"] = PASSWORD
    try:
        before = clock()
        changes = [
            ("POST", "/reset"), ("POST", "/tick"), ("POST", "/clock"), ("POST", "/weather/events"),
            ("DELETE", "/weather/events"), ("DELETE", "/weather/events/EV-1"),
            ("POST", "/machines/M1/stop"), ("POST", "/machines/M1/repair"), ("DELETE", "/downtime/DT-1"),
        ]
        for method, path in changes:
            response = client.open(path, method=method, json={})
            check(f"{method} {path} asks for the password",
                  response.status_code == 401 and "Basic" in response.headers.get("WWW-Authenticate", ""),
                  response.status_code)
        check("nothing changed", clock() == before)
        for path in ("/factory/", "/dashboard/classic", "/machines", "/clock", "/schedule"):
            check(f"looking at {path} is open", client.get(path).status_code == 200)
        check("the meter sync is open", client.post("/solar/sync").status_code == 200)
        check("a wrong password is refused",
              client.post("/tick", json={}, headers=basic("wrong")).status_code == 401)
        check("the right password works",
              client.post("/tick", json={}, headers=basic(PASSWORD)).status_code == 200)
        check("another site cannot use the saved password",
              client.post("/tick", json={}, headers={**basic(PASSWORD), "Sec-Fetch-Site": "cross-site"}).status_code == 403)
        check("approving still needs the manager key, not the password",
              client.post("/approve/A1", json={"plan_id": "P"}, headers=basic(PASSWORD)).status_code == 403)
        check("scheduling still needs an approval",
              client.post("/schedule", json={"approval_id": "x", "plan": {}}).status_code == 403)
        check("the agent's HTTP layer sends the password", agent.operator_auth() == ("solarflow", PASSWORD))
    finally:
        os.environ["DASHBOARD_PASSWORD"] = ""
    check("without a password the agent sends none", agent.operator_auth() is None)


def queue_job(plan_id, units=100):
    start = controller.STATE["clock"].replace(hour=8) + timedelta(days=1)
    client.post(f"/approve/AP-{plan_id}", json={"plan_id": plan_id}, headers={"X-Manager-Key": "test-manager-key"})
    response = client.post("/schedule", json={"approval_id": f"AP-{plan_id}", "plan": {"plan_id": plan_id, "jobs": [
        {"machine_id": "M1", "order_id": "ORD-1", "order_name": "طلبية سامر", "units": units,
         "start_at": controller.iso(start)}]}})
    check(f"{plan_id} is queued", response.status_code == 200, response.get_json())
    return start


def test_real_clock():
    client.post("/reset", json={"clock": "now"})
    real_hour = controller.current_hour
    now = real_hour()
    try:
        controller.current_hour = lambda: now + timedelta(hours=3)
        check("off by default: the clock waits", clock() == controller.iso(now))
        os.environ["REAL_CLOCK"] = "1"
        controller.STATE["real_hour"] = now
        check("three real hours move the clock three hours", clock() == controller.iso(now + timedelta(hours=3)))
        check("the same hour is not counted twice", clock() == controller.iso(now + timedelta(hours=3)))
        check("the solar meter follows", controller.STATE["solar_kw"] == float((now + timedelta(hours=3)).hour))
        client.post("/tick", json={"hours": 5})
        controller.current_hour = lambda: now + timedelta(hours=4)
        check("after a jump the clock goes on from there", clock() == controller.iso(now + timedelta(hours=9)))
        client.post("/reset")
        check("reset returns to the real hour", clock() == controller.iso(now + timedelta(hours=4)))
        start = queue_job("PLAN-RC")
        controller.current_hour = lambda: start + timedelta(hours=10)
        history = client.get("/history").get_json()["history"]
        check("machines finish work as real time passes", history and history[-1]["order_id"] == "ORD-1", history)
    finally:
        controller.current_hour = real_hour
        os.environ["REAL_CLOCK"] = ""
        client.post("/reset", json={"clock": "now"})


def test_saved_state():
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "sub" / "state.json"
        os.environ["FACTORY_STATE_FILE"] = str(path)
        try:
            check("no file yet: nothing is loaded", controller.load_state() is False)
            client.post("/reset", json={"clock": "now"})
            queue_job("PLAN-S")
            client.post("/machines/M2/stop", json={"reason": "motor"})
            pages = ("/schedule", "/machines", "/downtime", "/commands", "/approvals", "/changes", "/clock")
            before = {page: client.get(page).get_json() for page in pages}
            saved = path.read_text(encoding="utf-8")
            client.post("/reset", json={"clock": "2030-01-01T08:00"})
            path.write_text(saved, encoding="utf-8")
            check("the saved state loads", controller.load_state() is True)
            for page in pages:
                check(f"{page} is the same after a restart", client.get(page).get_json() == before[page])
            check("the loaded queue still runs",
                  client.post("/tick", json={"hours": 48}).get_json()["history"][-1]["order_id"] == "ORD-1")
            path.write_text("{broken", encoding="utf-8")
            try:
                controller.load_state()
                check("a damaged file is an error", False)
            except ValueError:
                check("a damaged file is an error, not an empty factory", True)
        finally:
            os.environ["FACTORY_STATE_FILE"] = ""
            client.post("/reset", json={"clock": "now"})


def test_private_bot():
    sent, asked = [], []

    async def reply_text(text, **_):
        sent.append(text)

    def update(user_id):
        return SimpleNamespace(effective_user=SimpleNamespace(id=user_id), effective_chat=None,
                               message=SimpleNamespace(text="Plan", reply_text=reply_text))

    async def fake_answer(_update, _message, user_id, _text, *_):
        asked.append(user_id)

    real = telegram_bot.answer_with_agent
    telegram_bot.answer_with_agent = fake_answer
    os.environ["MANAGER_USER_ID"] = "111"
    try:
        for handler in (telegram_bot.start, telegram_bot.new_conversation, telegram_bot.handle_message):
            sent.clear()
            asyncio.run(handler(update(222), None))
            check(f"{handler.__name__} refuses a stranger and shows their ID",
                  len(sent) == 1 and "222" in sent[0] and "dashboard" not in sent[0], sent)
        check("a stranger never reaches the model", asked == [])
        asyncio.run(telegram_bot.handle_message(update(111), None))
        check("the manager does", asked == [111])
    finally:
        telegram_bot.answer_with_agent = real
        os.environ["MANAGER_USER_ID"] = ""


def test_settings():
    problems = serve.prepare({})
    check("every missing setting is named", len(problems) == len(serve.REQUIRED), problems)
    good = {name: "1234567890x" for name in serve.REQUIRED}
    good["MANAGER_USER_ID"] = "111"
    env = {**good, "DATA_DIR": "/data", "PORT": "8080", "RAILWAY_PUBLIC_DOMAIN": "x.up.railway.app",
           "FACTORY_URL": "http://elsewhere"}
    check("complete settings are accepted", serve.prepare(env) == [])
    check("data goes to the persistent disk",
          Path(env["SOLARFLOW_DB"]).parent == Path("/data") and Path(env["FACTORY_STATE_FILE"]).parent == Path("/data"))
    check("the bot uses the local controller", env["FACTORY_URL"] == "http://127.0.0.1:8080")
    check("the dashboard link is the public one", env["DASHBOARD_URL"] == "https://x.up.railway.app/dashboard")
    check("the manager key is generated", len(env["MANAGER_KEY"]) >= 32)
    check("a short password is refused", serve.prepare({**good, "DASHBOARD_PASSWORD": "short"}) != [])
    demo = {"ANTHROPIC_API_KEY": "k", "DASHBOARD_PASSWORD": PASSWORD, "REAL_CLOCK": "1"}
    cli.prepare_environment(demo)
    check("the terminal demo ignores the online settings", not demo["DASHBOARD_PASSWORD"] and not demo["REAL_CLOCK"])


if __name__ == "__main__":
    test_password()
    test_real_clock()
    test_saved_state()
    test_private_bot()
    test_settings()
    print("\nAll online tests passed.")
