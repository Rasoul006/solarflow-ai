"""Tests for the one-command terminal demo (src/cli.py).

Run from the project root:

    python src/test_cli.py

No LLM, network, or controller is needed: the agent and the HTTP layer are
test doubles that exist only in this file, and the database is temporary.
"""

from __future__ import annotations

import os
import tempfile
from contextlib import contextmanager
from pathlib import Path

import requests

import cli
import database

PLAN = {
    "jobs": [
        {
            "machine_id": "M1",
            "order_id": "ORD-1",
            "units": 100,
            "start_at": "2026-12-16T11:00",
            "end_at": "2026-12-16T13:00",
        }
    ],
    "orders": [
        {
            "id": "ORD-1",
            "units": 100,
            "deadline": "2026-12-16T18:00",
            "finish_at": "2026-12-16T13:00",
            "status": "on_time",
            "solar_kwh": 18.5,
            "grid_kwh": 1.5,
            "cost_jod": 0.089,
            "co2_kg": 0.69,
        }
    ],
    "totals": {
        "solar_kwh": 18.5,
        "grid_kwh": 1.5,
        "cost_jod": 0.089,
        "co2_kg": 0.69,
        "on_time": 1,
        "late": 0,
    },
    "infeasible": [],
    "assumptions": [],
}


def check(label: str, condition: bool, detail: object = "") -> None:
    if condition:
        print(f"PASS  {label}")
    else:
        raise AssertionError(f"FAIL  {label}  {detail}")


class FakeResponse:
    def __init__(self, status_code: int, body: dict):
        self.status_code = status_code
        self._body = body

    def json(self) -> dict:
        return self._body


class FakeHttp:
    """Answers the controller routes the chat uses and records every call."""

    def __init__(self, schedule_status: int = 200, offline: bool = False):
        self.calls: list[tuple[str, str]] = []
        self.schedule_status = schedule_status
        self.offline = offline

    def _record(self, method: str, url: str):
        self.calls.append((method, url))
        if self.offline:
            raise requests.exceptions.ConnectionError("offline")

    def post(self, url, json=None, headers=None, timeout=None):
        self._record("POST", url)
        if "/approve/" in url:
            return FakeResponse(200, {"approved": True})
        if url.endswith("/schedule"):
            if self.schedule_status != 200:
                return FakeResponse(self.schedule_status, {"error": "jobs overlap on M1"})
            return FakeResponse(200, {"scheduled": True, "clock": "2026-12-16T08:00"})
        if url.endswith("/solar/sync"):
            return FakeResponse(
                200, {"meter": {"load_kw": 10, "solar_kw": 25.5, "grid_kw": 0.0}, "source": "test"}
            )
        if url.endswith("/tick"):
            return FakeResponse(
                200,
                {
                    "clock": "2026-12-16T11:00",
                    "machines": [{"id": "M1", "status": "running", "job": "ORD-1"}],
                    "meter": {"load_kw": 10, "solar_kw": 12.0, "grid_kw": 0.0},
                    "history": [],
                },
            )
        raise AssertionError(f"unexpected POST {url}")

    def get(self, url, timeout=None):
        self._record("GET", url)
        if url.endswith("/schedule"):
            return FakeResponse(
                200,
                {
                    "clock": "2026-12-16T08:00",
                    "machines": [
                        {
                            "id": "M1",
                            "status": "scheduled",
                            "queue": [{"order_id": "ORD-1", "start_at": "2026-12-16T11:00"}],
                        }
                    ],
                },
            )
        if url.endswith("/history"):
            return FakeResponse(200, {"history": []})
        if "/commands" in url:
            return FakeResponse(200, {"commands": [{
                "at": "2026-12-16T08:00", "command": "QUEUE", "machine_id": "M1", "order_id": "ORD-1",
                "units": 100, "start_at": "2026-12-16T11:00", "end_at": "2026-12-16T13:00", "plan_id": "PLAN-x",
            }], "total": 1})
        if url.endswith("/clock"):
            return FakeResponse(200, {"clock": "2026-12-16T08:00"})
        raise AssertionError(f"unexpected GET {url}")


class Script:
    """Feeds scripted lines to the chat and captures what it writes."""

    def __init__(self, lines: list[str]):
        self.lines = list(lines)
        self.prompts: list[str] = []
        self.output: list[str] = []

    def read(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if not self.lines:
            raise EOFError
        return self.lines.pop(0)

    def write(self, text: str) -> None:
        self.output.append(text)

    @property
    def text(self) -> str:
        return "\n".join(self.output)


@contextmanager
def temp_db():
    previous = os.environ.get("SOLARFLOW_DB")
    with tempfile.TemporaryDirectory() as directory:
        os.environ["SOLARFLOW_DB"] = str(Path(directory) / "test.db")
        try:
            database.init_db()
            yield
        finally:
            if previous is None:
                os.environ.pop("SOLARFLOW_DB", None)
            else:
                os.environ["SOLARFLOW_DB"] = previous


def proposing_agent(plan_ids: list[str]):
    """A test double for ask_agent that proposes a stored plan."""

    def agent(user_id, text):
        plan_id = database.create_plan(dict(PLAN))
        plan_ids.append(plan_id)
        return {"reply": "**Here** is the plan.", "pending_plan_id": plan_id}

    return agent


def status(plan_id: str) -> str:
    return database.get_plan_record(plan_id)["status"]


def main() -> None:
    previous_key = os.environ.get("MANAGER_KEY")
    os.environ["MANAGER_KEY"] = "test-cli-key"
    try:
        run_checks()
    finally:
        if previous_key is None:
            os.environ.pop("MANAGER_KEY", None)
        else:
            os.environ["MANAGER_KEY"] = previous_key
    print("\nAll terminal demo tests passed.")


def run_checks() -> None:
    base = "http://factory.test"
    os.environ["FACTORY_URL"] = base

    # 1. Setup needs only the Anthropic key and fills in safe defaults.
    env = {}
    try:
        cli.prepare_environment(env)
        raised = False
    except cli.SetupError as error:
        raised = "ANTHROPIC_API_KEY" in str(error)
    check("a missing Anthropic key is a clear setup error", raised)

    env = {"ANTHROPIC_API_KEY": "sk-ant-test"}
    notes = cli.prepare_environment(env)
    check("the model defaults to claude-haiku-5-5", env["ANTHROPIC_MODEL"] == "claude-haiku-5-5", env)
    check(
        "a session MANAGER_KEY is generated when none is set",
        len(env["MANAGER_KEY"]) >= 32 and notes.get("manager_key") == "generated",
        notes,
    )
    check("the demo uses its own database file", env["SOLARFLOW_DB"].endswith("demo.db"), env)

    env = {"ANTHROPIC_API_KEY": "sk-ant-test", "MANAGER_KEY": "kept", "ANTHROPIC_MODEL": "m"}
    cli.prepare_environment(env)
    check("existing settings are kept", env["MANAGER_KEY"] == "kept" and env["ANTHROPIC_MODEL"] == "m", env)

    # 2. Yes approves: /approve then /schedule, and the plan is scheduled.
    with temp_db():
        database.save_order("ORD-1", 100, "2026-12-16T18:00", 1)
        plan_ids: list[str] = []
        script = Script(["Plan all active orders", "yes", "/quit"])
        http = FakeHttp()
        cli.run_chat(base, read=script.read, write=script.write, agent=proposing_agent(plan_ids), http=http)
        posts = [url for method, url in http.calls if method == "POST"]
        check("yes calls /approve then /schedule", len(posts) == 2 and "/approve/APR-" in posts[0] and posts[1].endswith("/schedule"), posts)
        check("yes schedules the plan", status(plan_ids[0]) == "scheduled")
        check("the plan card is shown before the question", "Solar: 18.5 kWh" in script.text, script.text)
        check("the approval question asks about the plan", any("Approve this plan" in prompt for prompt in script.prompts), script.prompts)
        check("stray Markdown is stripped from replies", "SolarFlow> Here is the plan." in script.text, script.text)

    # 3. No rejects without calling the controller. Arabic answers work.
    for answer in ("no", "لا"):
        with temp_db():
            database.save_order("ORD-1", 100, "2026-12-16T18:00", 1)
            plan_ids = []
            script = Script(["Plan all active orders", answer, "/quit"])
            http = FakeHttp()
            cli.run_chat(base, read=script.read, write=script.write, agent=proposing_agent(plan_ids), http=http)
            check(f"answer '{answer}' rejects the plan", status(plan_ids[0]) == "rejected")
            check(f"answer '{answer}' never calls the controller", http.calls == [], http.calls)

    # 3b. After a rejection the chat asks why and the agent gets the reason.
    with temp_db():
        database.save_order("ORD-1", 100, "2026-12-16T18:00", 1)
        plan_ids = []
        seen = []
        propose = proposing_agent(plan_ids)

        def recording(user_id, text):
            seen.append(text)
            return propose(user_id, text)

        script = Script(["Plan all active orders", "no", "1", "no", "", "/quit"])
        cli.run_chat(base, read=script.read, write=script.write, agent=recording, http=FakeHttp())
        check("the chat asks why the plan was rejected", "Why did you reject" in script.text, script.text)
        check("the reason goes to the agent with the rejected plan",
              len(seen) == 2 and seen[1].startswith(f"[Plan {plan_ids[0]} was rejected. Reason: a delivery deadline"),
              seen)
        check("skipping the reason asks nothing more", len(seen) == 2, seen)

    # 4. Only an explicit yes approves; anything else asks again.
    with temp_db():
        database.save_order("ORD-1", 100, "2026-12-16T18:00", 1)
        plan_ids = []
        script = Script(["Plan all active orders", "maybe", "", "نعم", "/quit"])
        http = FakeHttp()
        cli.run_chat(base, read=script.read, write=script.write, agent=proposing_agent(plan_ids), http=http)
        check("an unclear answer asks again", "Please answer yes or no" in script.text, script.text)
        check("an Arabic yes approves", status(plan_ids[0]) == "scheduled")

    # 5. Input ending at the question counts as no.
    with temp_db():
        database.save_order("ORD-1", 100, "2026-12-16T18:00", 1)
        plan_ids = []
        script = Script(["Plan all active orders"])
        cli.run_chat(base, read=script.read, write=script.write, agent=proposing_agent(plan_ids), http=FakeHttp())
        check("closing the input at the question rejects", status(plan_ids[0]) == "rejected")

    # 6. A refused schedule says nothing was started.
    with temp_db():
        database.save_order("ORD-1", 100, "2026-12-16T18:00", 1)
        plan_ids = []
        script = Script(["Plan all active orders", "yes", "/quit"])
        cli.run_chat(
            base, read=script.read, write=script.write,
            agent=proposing_agent(plan_ids), http=FakeHttp(schedule_status=400),
        )
        check("a refused schedule marks the plan failed", status(plan_ids[0]) == "failed")
        check("a refused schedule says nothing was started", "Nothing was started" in script.text, script.text)

    # 7. Agent failures are reported and the chat keeps going.
    def broken(user_id, text):
        raise RuntimeError("model unavailable")

    with temp_db():
        script = Script(["hello", "/quit"])
        cli.run_chat(base, read=script.read, write=script.write, agent=broken, http=FakeHttp())
        check("an agent failure is reported", "could not run" in script.text and "Nothing was scheduled" in script.text, script.text)
        check("the chat continues after a failure", script.prompts.count("\nyou> ") == 2, script.prompts)

    # 8. Commands talk to the controller and never to the agent.
    def never(user_id, text):
        raise AssertionError("commands must not reach the agent")

    with temp_db():
        script = Script(["/tick 3", "/schedule", "/history", "/dashboard", "/help", "/tick x", "/what", "/quit"])
        http = FakeHttp()
        cli.run_chat(base, read=script.read, write=script.write, agent=never, http=http)
        check("/tick advances the clock", ("POST", f"{base}/tick") in http.calls and "Clock: 2026-12-16T11:00" in script.text, script.text)
        check(
            "/tick moves the solar meter to the new hour",
            ("POST", f"{base}/solar/sync") in http.calls and "solar 25.5 kW" in script.text,
            script.text,
        )
        check("/schedule shows the queue", "M1: scheduled, 1 job(s) queued" in script.text, script.text)
        check("/history explains an empty history", "No finished jobs yet" in script.text, script.text)
        check("/dashboard shows the address", f"{base}/dashboard" in script.text, script.text)
        check("/help lists example requests", "Plan all active orders" in script.text, script.text)
        check("/help explains priorities", "1 = urgent" in script.text and "3 = low" in script.text, script.text)
        check("a bad /tick shows usage", "Usage: /tick 3" in script.text, script.text)
        check("an unknown command is explained", "Unknown command /what" in script.text, script.text)

    # 9. An offline controller does not crash the chat.
    with temp_db():
        script = Script(["/tick", "/quit"])
        cli.run_chat(base, read=script.read, write=script.write, agent=never, http=FakeHttp(offline=True))
        check("an offline controller is reported", "unreachable" in script.text, script.text)

    # 10. /commands shows the controller's command log.
    with temp_db():
        script = Script(["/commands", "/quit"])
        cli.run_chat(base, read=script.read, write=script.write, agent=never, http=FakeHttp())
        check("/commands lists logged commands", "QUEUE  M1 ORD-1 100u 11:00-13:00 (PLAN-x)" in script.text, script.text)

    # 11. /monitor shows a comparison notice only: no card, no question.
    with temp_db():
        report = {"plan_id": "PLAN-old"}

        def monitor(context, alerted):
            return [{"kind": "forecast_notice", "plan_id": "PLAN-old", "report": report,
                     "draft_id": "DRAFT-x", "message": "fallback", "proposed_plan_id": None}]

        script = Script(["/monitor", "/quit"])
        http = FakeHttp()
        cli.run_chat(base, read=script.read, write=script.write, agent=never, http=http, monitor=monitor,
                     notice=lambda user, rep: "The solar forecast changed for approved plan PLAN-old.")
        check("/monitor shows the forecast notice", "The solar forecast changed for approved plan PLAN-old" in script.text, script.text)
        check("/monitor asks no approval question", not any("Approve" in p for p in script.prompts), script.prompts)
        check("/monitor never calls the controller", http.calls == [], http.calls)

        script = Script(["/monitor", "/quit"])
        cli.run_chat(base, read=script.read, write=script.write, agent=never, http=FakeHttp(), monitor=lambda c, a: [])
        check("/monitor says when nothing changed", "No significant forecast change" in script.text, script.text)

if __name__ == "__main__":
    # The whole run uses a temporary database, so no test can ever write to
    # the real data/solarflow.db (some tests call the agent without temp_db).
    with tempfile.TemporaryDirectory() as run_directory:
        os.environ["SOLARFLOW_DB"] = str(Path(run_directory) / "run.db")
        database.init_db()
        main()
