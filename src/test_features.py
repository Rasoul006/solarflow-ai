"""End-to-end tests for order names, start times, locks, and machine stops.

Run from the project root:

    ./venv/bin/python src/test_features.py

The real controller runs in-process (Flask test client), the database is a
temporary file, and the solar forecast is a fixed curve. No API key, no
internet, no Telegram.
"""

from __future__ import annotations

import os
import tempfile
from contextlib import closing, contextmanager
from pathlib import Path

os.environ["MANAGER_KEY"] = "test-features-key"

import agent
import approval
import controller
import database
import solar
from agent import AgentContext, run_tool

BASE = "http://factory.test"
CLIENT = controller.app.test_client()
START = "2026-12-16T08:00"


def check(label: str, condition: bool, detail: object = "") -> None:
    if condition:
        print(f"PASS  {label}")
    else:
        raise AssertionError(f"FAIL  {label}  {detail}")


def _path(url: str) -> str:
    assert url.startswith(BASE), url
    return url[len(BASE):] or "/"


def get_json(url: str, timeout: float = 10.0) -> dict:
    response = CLIENT.get(_path(url))
    assert response.status_code < 400, (url, response.get_json())
    return response.get_json()


def post_json(url: str, body: dict | None = None, timeout: float = 10.0) -> dict:
    response = CLIENT.post(_path(url), json=body or {})
    data = response.get_json() or {}
    if response.status_code >= 400:
        raise ValueError(data.get("error", f"HTTP {response.status_code}"))
    return data


class Reply:
    def __init__(self, response):
        self.status_code = response.status_code
        self._body = response.get_json()

    def json(self):
        return self._body


class Http:
    """What approval.py uses, routed to the in-process controller."""

    def post(self, url, json=None, headers=None, timeout=None):
        return Reply(CLIENT.post(_path(url), json=json, headers=headers or {}))

    def get(self, url, timeout=None):
        return Reply(CLIENT.get(_path(url)))


def sunny(date_str: str, peak_kw: float = 80.0, loss_factor: float = 0.8, force_refresh: bool = False):
    hours = [
        {"time": f"{date_str}T{hour:02d}:00", "solar_kw": 40.0 if 9 <= hour < 16 else 0.0}
        for hour in range(24)
    ]
    curve = solar.SolarCurve(hours)
    curve.source = "test"
    return curve


@contextmanager
def fresh_factory():
    previous = os.environ.get("SOLARFLOW_DB"), os.environ.get("FACTORY_URL")
    with tempfile.TemporaryDirectory() as directory:
        os.environ["SOLARFLOW_DB"] = str(Path(directory) / "test.db")
        os.environ["FACTORY_URL"] = BASE
        database.init_db()
        CLIENT.post("/reset", json={"clock": START})
        try:
            yield AgentContext(
                factory_url=BASE, get_json=get_json, post_json=post_json, solar_curve=sunny,
                reports_dir=Path(directory) / "reports",
            )
        finally:
            for key, value in zip(("SOLARFLOW_DB", "FACTORY_URL"), previous):
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


def plan_and_approve(context: AgentContext, strategy: str = "solarflow") -> str:
    if strategy == "replan":
        proposed = run_tool("propose_plan", {"strategy": "replan"}, context)
    else:
        planned = run_tool("run_scheduler", {"strategy": strategy}, context)
        assert "error" not in planned, planned
        proposed = run_tool("propose_plan", {"strategy": strategy}, context)
    assert "plan_id" in proposed, proposed
    message = approval.approve_plan(proposed["plan_id"], http=Http())
    assert "approved" in message, message
    return proposed["plan_id"]


def queued_jobs() -> list[dict]:
    jobs = []
    for machine in get_json(f"{BASE}/schedule")["machines"]:
        jobs.extend(machine["queue"])
    return jobs


def test_names() -> None:
    with fresh_factory() as context:
        added = run_tool("add_order", {"name": "أبو محمد", "units": 200,
                                       "deadline": "2026-12-17T18:00", "priority": 2}, context)
        check("an order is added by name", added.get("saved") is True, added)
        check("the internal ID is made automatically", added["order"]["id"] == "ORD-1", added)
        again = run_tool("add_order", {"name": "ابو محمد", "units": 50,
                                       "deadline": "2026-12-17T18:00", "priority": 2}, context)
        check("a second open order with the same name is refused",
              "already called" in again.get("error", ""), again)
        run_tool("add_order", {"name": "Al Noor Bakery", "units": 100,
                               "deadline": "2026-12-18T12:00", "priority": 1}, context)
        found = agent.resolve_order("ابو محمد")
        check("names match without Arabic hamza differences", found["name"] == "أبو محمد", found)
        check("a name with the word 'order' in front still matches",
              agent.resolve_order("طلب أبو محمد")["id"] == "ORD-1")
        check("a unique part of a name matches", agent.resolve_order("noor")["name"] == "Al Noor Bakery")
        renamed = run_tool("update_order", {"order": "أبو محمد", "new_name": "أبو محمد - كراسي"}, context)
        check("an order can be renamed", renamed["order"]["name"] == "أبو محمد - كراسي", renamed)
        listed = run_tool("list_orders", {}, context)
        check("list_orders shows names", {o["name"] for o in listed["orders"]}
              == {"أبو محمد - كراسي", "Al Noor Bakery"}, listed)
        past = run_tool("add_order", {"name": "Late one", "units": 10,
                                      "deadline": "2026-12-15T10:00", "priority": 2}, context)
        check("a deadline in the past is refused", "already passed" in past.get("error", ""), past)

        plan_id = plan_and_approve(context)
        names = {job["order_name"] for job in queued_jobs()}
        check("the factory queue carries the order names",
              names == {"أبو محمد - كراسي", "Al Noor Bakery"}, names)
        machines = get_json(f"{BASE}/machines")["machines"]
        check("machines show the name of their job",
              any(m.get("job_name") in names for m in machines), machines)
        card = approval.format_plan_card(plan_id, database.get_plan(plan_id))
        check("the plan card shows names, not IDs", "ORD-" not in card and "Al Noor Bakery" in card, card)


def test_start_times() -> None:
    with fresh_factory() as context:
        run_tool("add_order", {"name": "Material Thursday", "units": 100, "deadline": "2026-12-18T18:00",
                               "priority": 1, "earliest_start": "2026-12-17T10:00"}, context)
        past = run_tool("add_order", {"name": "Exactly 7", "units": 100, "deadline": "2026-12-18T18:00",
                                      "priority": 2, "fixed_start": "2026-12-16T07:00"}, context)
        check("a fixed start in the past is refused", "already passed" in past.get("error", ""), past)
        run_tool("add_order", {"name": "Exactly 7", "units": 100, "deadline": "2026-12-18T18:00",
                               "priority": 2, "fixed_start": "2026-12-17T06:00"}, context)
        bad = run_tool("update_order", {"order": "Exactly 7", "fixed_start": "2026-12-16T07:30"}, context)
        check("a start not on the hour is refused", "on the hour" in bad.get("error", ""), bad)
        run_tool("update_order", {"order": "Exactly 7", "fixed_start": "2026-12-17T07:00"}, context)
        plan = run_tool("run_scheduler", {}, context)
        rows = {row["name"]: row for row in plan["orders"]}
        jobs = {}
        for job in plan["jobs"]:
            jobs.setdefault(job["order_name"], []).append(job["start_at"])
        check("an earliest start is respected", min(jobs["Material Thursday"]) >= "2026-12-17T10:00", jobs)
        check("a fixed start starts exactly then", min(jobs["Exactly 7"]) == "2026-12-17T07:00", jobs)
        check("the plan rows show the start constraints",
              rows["Material Thursday"].get("earliest_start") == "2026-12-17T10:00"
              and rows["Exactly 7"].get("fixed_start") == "2026-12-17T07:00", rows)
        cleared = run_tool("update_order", {"order": "Exactly 7", "fixed_start": "none"}, context)
        check("a fixed start can be removed", "fixed_start" not in cleared["order"], cleared)

        plan_and_approve(context)
        change = run_tool("update_order", {"order": "Material Thursday",
                                           "earliest_start": "2026-12-18T09:00"}, context)
        check("a start change on a planned order returns a replan",
              change.get("changed_now") is False and change.get("replan"), change)
        replan = context.last_plans["replan"]
        starts = [j["start_at"] for j in replan["jobs"] if j["order_name"] == "Material Thursday"]
        check("the replan respects the new earliest start", starts and min(starts) >= "2026-12-18T09:00", starts)
        plan_and_approve(context, "replan")
        stored = database.get_order(agent.resolve_order("Material Thursday")["id"])
        check("approval applies the new earliest start", stored["earliest_start"] == "2026-12-18T09:00", stored)


def test_more_units_after_start() -> None:
    with fresh_factory() as context:
        run_tool("add_order", {"name": "Growing", "units": 100, "deadline": "2026-12-17T18:00",
                               "priority": 1}, context)
        plan_and_approve(context)
        first = min(queued_jobs(), key=lambda j: j["start_at"])
        hours = int(first["start_at"][11:13]) - 8 + 1
        CLIENT.post("/tick", json={"hours": hours})
        check("the job has started", any(j["started"] for j in queued_jobs()), queued_jobs())
        more = run_tool("update_order", {"order": "Growing", "units": 300}, context)
        check("units can grow after the order started", more.get("replan") is not None, more)
        check("the replan knows what is already made", more["already_started_units"] > 0, more)
        plan_and_approve(context, "replan")
        stored = database.get_order(agent.resolve_order("Growing")["id"])
        check("approval applies the larger quantity", stored["units"] == 300, stored)
        total = sum(j["units"] for j in queued_jobs() if j["order_name"] == "Growing")
        check("the extra units are queued as new work", total >= 200, queued_jobs())
        less = run_tool("update_order", {"order": "Growing", "units": 1}, context)
        check("units cannot drop below what is made",
              "cannot be reduced" in less.get("error", "") or "already started" in less.get("error", ""), less)


def test_lock() -> None:
    with fresh_factory() as context:
        run_tool("add_order", {"name": "Keep me", "units": 140, "deadline": "2026-12-17T18:00",
                               "priority": 1}, context)
        run_tool("add_order", {"name": "Flexible", "units": 140, "deadline": "2026-12-17T18:00",
                               "priority": 2}, context)
        plan_and_approve(context)
        before = {(j["order_name"], j["machine_id"], j["start_at"]) for j in queued_jobs()
                  if j["order_name"] == "Keep me"}
        locked = run_tool("lock_order", {"order": "Keep me", "locked": True}, context)
        check("an order can be locked", locked["order"].get("locked") is True, locked)
        machine = next(iter(before))[1]
        stopped = run_tool("stop_machine", {"machine_id": machine.lower(), "reason": "test"}, context)
        check("a stop on the locked order's machine reports it",
              stopped.get("locked_jobs_on_stopped_machine"), stopped)
        if stopped.get("replan"):
            jobs = context.last_plans["replan"]["jobs"]
            check("the replan does not move the locked order",
                  all(j["order_name"] != "Keep me" for j in jobs), jobs)
        unlocked = run_tool("lock_order", {"order": "Keep me", "locked": False}, context)
        check("an order can be unlocked", "locked" not in unlocked["order"], unlocked)


def test_machine_stop_and_repair() -> None:
    with fresh_factory() as context:
        run_tool("add_order", {"name": "Big job", "units": 400, "deadline": "2026-12-18T18:00",
                               "priority": 1}, context)
        run_tool("add_order", {"name": "Small job", "units": 100, "deadline": "2026-12-18T18:00",
                               "priority": 2}, context)
        plan_and_approve(context)
        used = sorted({j["machine_id"] for j in queued_jobs()})
        target = used[0]
        bad = run_tool("stop_machine", {"machine_id": "M9"}, context)
        check("an unknown machine is refused", "unknown machine" in bad.get("error", ""), bad)
        stopped = run_tool("stop_machine", {"machine_id": target, "reason": "motor fault"}, context)
        check("a stop on a busy machine returns a replan", stopped.get("replan"), stopped)
        check("the result names the orders on the stopped machine",
              stopped.get("jobs_on_stopped_machine"), stopped)
        replan = context.last_plans["replan"]
        check("the replan avoids the stopped machine",
              all(j["machine_id"] != target for j in replan["jobs"]), replan["jobs"])
        status = run_tool("get_factory_status", {}, context)
        check("factory status shows the stop",
              any(m.get("stopped") for m in status["machines"] if m["id"] == target), status)
        machines = {m["id"]: m for m in get_json(f"{BASE}/machines")["machines"]}
        check("the controller marks the machine down", machines[target]["down"] is True, machines[target])

        new_plan = plan_and_approve(context, "replan")
        check("the replacement was queued",
              all(j["machine_id"] != target for j in queued_jobs()), queued_jobs())
        manual = CLIENT.post("/schedule", json={})
        check("the controller still guards scheduling", manual.status_code in (403, 400), manual.get_json())

        repaired = run_tool("repair_machine", {"machine_id": target}, context)
        check("a machine can be repaired", repaired.get("working_again") is True, repaired)
        machines = {m["id"]: m for m in get_json(f"{BASE}/machines")["machines"]}
        check("the controller marks it working again", machines[target]["down"] is False, machines[target])
        again = run_tool("repair_machine", {"machine_id": target}, context)
        check("repairing a working machine is refused", "not stopped" in again.get("error", ""), again)
        check("the approved replacement stays the latest plan",
              database.get_plan_record(new_plan)["status"] == "scheduled")


def test_paused_job_waits() -> None:
    with fresh_factory() as context:
        run_tool("add_order", {"name": "Runner", "units": 200, "deadline": "2026-12-18T18:00",
                               "priority": 1}, context)
        plan_and_approve(context)
        job = min(queued_jobs(), key=lambda j: j["start_at"])
        hours = int(job["start_at"][11:13]) - 8 + 1
        CLIENT.post("/tick", json={"hours": hours})
        made = job["units"] - next(j for j in queued_jobs() if j["machine_id"] == job["machine_id"])["remaining"]
        stopped = run_tool("stop_machine", {"machine_id": job["machine_id"]}, context)
        check("a started job on a stopped machine is reported as paused", stopped.get("paused_jobs"), stopped)
        CLIENT.post("/tick", json={"hours": 2})
        left = next(j for j in queued_jobs() if j["machine_id"] == job["machine_id"])
        check("a stopped machine produces nothing", job["units"] - left["remaining"] == made, left)
        run_tool("repair_machine", {"machine_id": job["machine_id"]}, context)
        CLIENT.post("/tick", json={"hours": 1})
        left = [j for j in queued_jobs() if j["machine_id"] == job["machine_id"]]
        check("after the repair the job continues",
              not left or job["units"] - left[0]["remaining"] > made, left)


def test_status_explain_and_done() -> None:
    with fresh_factory() as context:
        run_tool("add_order", {"name": "أبو محمد", "units": 200, "deadline": "2026-12-16T18:00",
                               "priority": 1}, context)
        status = run_tool("order_status", {"order": "ابو محمد"}, context)
        check("an unplanned order says it is not planned yet", "not planned" in status["summary"], status)
        plan_id = plan_and_approve(context)
        status = run_tool("order_status", {"order": "أبو محمد"}, context)
        check("a planned order shows an expected finish before the deadline",
              status.get("on_time") is True and status.get("expected_finish"), status)
        check("nothing is made before the job starts", status["units_made"] == 0, status)
        why = run_tool("explain_order", {"order": "أبو محمد"}, context)
        check("explain_order gives hour-by-hour facts", why["hours"] and why["reasons"], why)
        check("explain_order shows the tariff period of each hour",
              all(h["tariff_period"] for h in why["hours"]), why["hours"])
        viewed = run_tool("get_plan", {}, context)
        check("get_plan shows orders by name", viewed["orders"][0]["order"] == "أبو محمد", viewed)
        check("get_plan returns the approved plan", viewed["plan_id"] == plan_id, viewed)

        first = min(queued_jobs(), key=lambda j: j["start_at"])
        CLIENT.post("/tick", json={"hours": int(first["start_at"][11:13]) - 8 + 1})
        status = run_tool("order_status", {"order": "أبو محمد"}, context)
        check("progress counts units made", 0 < status["units_made"] < 200, status)
        CLIENT.post("/tick", json={"hours": 12})
        done = agent.sync_finished_orders(context)
        check("a finished order is marked done", done and done[0]["name"] == "أبو محمد", done)
        status = run_tool("order_status", {"order": "أبو محمد"}, context)
        check("a done order reports it finished on time",
              status["percent_done"] == 100 and status.get("on_time") is True, status)


def test_reject_reason_message() -> None:
    import texts

    message = texts.reason_for_agent("PLAN-1", "deadline", "ar")
    check("the agent gets the rejected plan and the reason",
          message.startswith("[Plan PLAN-1 was rejected. Reason: a delivery deadline is fixed"), message)
    check("the manager's words stay in their language", "الموعد ثابت" in message, message)
    free = texts.reason_for_agent("PLAN-1", "other", "ar", "العميل غيّر الكمية")
    check("a written reason is passed on", "العميل غيّر الكمية" in free, free)
    check("AM/PM in English", texts.clock("2026-12-16T13:00") == "1:00 PM")
    check("AM/PM in Arabic", texts.clock("2026-12-16T09:00", "ar") == "9:00 ص")
    check("midnight is 12 AM", texts.clock("2026-12-16T00:00") == "12:00 AM")
    check("a whole time in Arabic", texts.when("2026-12-16T13:00", "ar") == "الأربعاء 16 كانون الأول، 1:00 م",
          texts.when("2026-12-16T13:00", "ar"))


def test_notices() -> None:
    import notices

    with fresh_factory() as context:
        run_tool("add_order", {"name": "أبو محمد", "units": 200, "deadline": "2026-12-16T18:00",
                               "priority": 1}, context)
        plan_and_approve(context)
        state: dict = {}
        notices.prime(context, state)
        check("startup sends nothing", notices.collect(context, state, "ar") == [])

        first = min(queued_jobs(), key=lambda j: j["start_at"])
        machine = first["machine_id"]
        changes_before = get_json(f"{BASE}/changes?since=0")["revision"]
        CLIENT.post(f"/machines/{machine}/stop", json={"reason": "عطل بالمحرك"})
        changes = get_json(f"{BASE}/changes?since={changes_before}")["changes"]
        check("a dashboard stop carries structured fields",
              changes[-1].get("machine_id") == machine and changes[-1].get("action") == "stop"
              and changes[-1].get("source") == "dashboard", changes)
        told = notices.collect(context, state, "ar", changes)
        check("a dashboard stop is told with the orders on it",
              any(machine in t and "أبو محمد" in t and "عطل بالمحرك" in t for t in told), told)
        check("the waiting order is reported at risk", any("⏸" in t for t in told), told)
        check("a risk is told only once", not any("⏸" in t for t in notices.collect(context, state, "ar")))
        check("no notice says simulation",
              not any("محاكاة" in t or "simulat" in t.lower() for t in told), told)

        before = get_json(f"{BASE}/changes?since=0")["revision"]
        run_tool("repair_machine", {"machine_id": machine}, context)
        chat = get_json(f"{BASE}/changes?since={before}")["changes"]
        check("a repair from the chat is marked as chat", chat[-1].get("source") == "chat", chat)
        check("the chat's own repair is not told again",
              not any("🔧" in t for t in notices.collect(context, state, "ar", chat)))

        CLIENT.post("/tick", json={"hours": 14})
        told = notices.collect(context, state, "ar")
        check("a finished order is told", any("✅" in t and "أبو محمد" in t for t in told), told)
        check("times are AM/PM", any(" م" in t or " ص" in t for t in told), told)

        CLIENT.post("/tick", json={"hours": 10})  # next day, after 6 AM
        told = notices.collect(context, state, "en")
        check("a morning summary is sent once a day", any(t.startswith("☀️") for t in told), told)
        check("the summary is not repeated",
              not any(t.startswith("☀️") for t in notices.collect(context, state, "en")))


def test_weather_messages() -> None:
    import notices

    with fresh_factory():
        def told(lang: str, action) -> list[str]:
            before = get_json(f"{BASE}/changes?since=0")["revision"]
            action()
            return notices.weather_messages(get_json(f"{BASE}/changes?since={before}")["changes"], lang)

        def add(start: str, end: str, percent: float):
            return lambda: CLIENT.post("/weather/events", json={"start": start, "end": end, "percent": percent})

        down = told("ar", add("2026-12-17T08:00", "2026-12-18T08:00", 30))
        check("a cloudy change is told with no approved plan", len(down) == 1 and "تغيّر الطقس فجأة" in down[0]
              and "30%" in down[0] and "8:00 ص" in down[0] and "الخطة" not in down[0], down)
        check("the weather message names no event and no simulation",
              "EV-" not in down[0] and "محاكاة" not in down[0], down)
        up = told("en", add("2026-12-17T08:00", "2026-12-18T08:00", 150))
        check("a sunnier change is told as a rise", len(up) == 1 and "changed suddenly" in up[0]
              and "rose to 150%" in up[0], up)
        check("a change for hours already passed is silent",
              told("ar", add("2026-12-15T08:00", "2026-12-15T12:00", 30)) == [])
        one = told("en", lambda: CLIENT.delete("/weather/events/EV-1"))
        check("removing one change is told", len(one) == 1 and "no longer applies" in one[0], one)
        rest = told("en", lambda: CLIENT.delete("/weather/events"))
        check("clearing the changes is told once", len(rest) == 1 and "no longer applies" in rest[0], rest)

    with fresh_factory() as context:
        run_tool("add_order", {"name": "أبو محمد", "units": 200, "deadline": "2026-12-18T18:00",
                               "priority": 1}, context)
        plan_and_approve(context)
        before = get_json(f"{BASE}/changes?since=0")["revision"]
        CLIENT.post("/weather/events", json={"start": "2026-12-16T08:00", "end": "2026-12-17T08:00", "percent": 95})
        changes = get_json(f"{BASE}/changes?since={before}")["changes"]
        told_plan = notices.weather_messages(changes, "ar")
        check("with an approved plan the message says it is being checked",
              len(told_plan) == 1 and "الخطة المعتمدة" in told_plan[0], told_plan)
        check("a small loss still sends no comparison", agent.react_to_changes(changes, context) == [])


def test_what_if() -> None:
    with fresh_factory() as context:
        run_tool("add_order", {"name": "أبو محمد", "units": 200, "deadline": "2026-12-17T18:00",
                               "priority": 2}, context)
        before_orders = database.get_orders(["active", "planned", "done", "cancelled"])
        result = run_tool("what_if", {"new_order": {"name": "زبون جديد", "units": 300,
                                                    "deadline": "2026-12-18T18:00"}}, context)
        check("what_if answers without saving", result.get("saved") is False and result.get("new_order"), result)
        check("the new order is shown by name", result["new_order"]["order"] == "زبون جديد", result)
        check("nothing was added to the orders", database.get_orders(["active", "planned", "done", "cancelled"]) == before_orders)
        check("no plan was stored", database.list_plans(["pending_approval", "scheduled", "rejected"]) == [])
        check("the factory queue is untouched", queued_jobs() == [])
        check("a what-if plan cannot be proposed",
              "what_if" not in context.last_plans and "solarflow" not in context.last_plans, context.last_plans)
        huge = run_tool("what_if", {"new_order": {"name": "ضخم", "units": 20000,
                                              "deadline": "2026-12-17T10:00"}}, context)
        check("a too-big order shows it cannot be met",
              huge["new_order"]["status"] in ("late", "cannot meet its deadline"), huge)
        plan_and_approve(context)
        down = run_tool("what_if", {"machine_down": {"machine_id": queued_jobs()[0]["machine_id"]}}, context)
        check("a machine what-if lists the approved work it would hit",
              down.get("approved_jobs_on_stopped_machine"), down)
        check("the machine was not really stopped",
              not any(m["down"] for m in get_json(f"{BASE}/machines")["machines"]))
        refused = run_tool("what_if", {"change_order": {"order": "أبو محمد", "units": 300}}, context)
        check("a planned order is sent to update_order", "update_order" in refused.get("error", ""), refused)
        empty = run_tool("what_if", {}, context)
        check("an empty what-if asks for the change", "describe the change" in empty.get("error", ""), empty)


def test_weird_inputs() -> None:
    """Fifteen odd requests: each is refused with a clear reason, nothing is saved."""
    with fresh_factory() as context:
        run_tool("add_order", {"name": "أبو محمد", "units": 200, "deadline": "2026-12-17T18:00",
                               "priority": 2}, context)
        run_tool("add_order", {"name": "أبو محمد الصغير", "units": 50, "deadline": "2026-12-18T18:00",
                               "priority": 2}, context)
        good = {"units": 100, "deadline": "2026-12-18T18:00", "priority": 2}
        cases = [
            ("zero units", "add_order", {"name": "A", **good, "units": 0}, "positive integer"),
            ("negative units", "add_order", {"name": "A", **good, "units": -5}, "positive integer"),
            ("units as text", "add_order", {"name": "A", **good, "units": "مية"}, "positive integer"),
            ("fractional units", "add_order", {"name": "A", **good, "units": 10.5}, "positive integer"),
            ("absurd quantity", "add_order", {"name": "A", **good, "units": 5_000_000}, "check the quantity"),
            ("deadline in the past", "add_order", {"name": "A", **good, "deadline": "2026-12-01T10:00"}, "already passed"),
            ("impossible date", "add_order", {"name": "A", **good, "deadline": "2026-11-31T10:00"}, "deadline must look like"),
            ("wrong year", "add_order", {"name": "A", **good, "deadline": "2036-12-18T10:00"}, "more than a year away"),
            ("priority 7", "add_order", {"name": "A", **good, "priority": 7}, "priority must be"),
            ("empty name", "add_order", {"name": "   ", **good}, "must not be empty"),
            ("very long name", "add_order", {"name": "x" * 200, **good}, "at most 60"),
            ("start after deadline", "add_order",
             {"name": "A", **good, "earliest_start": "2026-12-19T08:00"}, "not before the deadline"),
            ("ambiguous name", "update_order", {"order": "أبو", "units": 300}, "several"),
            ("unknown order", "cancel_order", {"order": "شركة غير موجودة"}, "unknown order"),
            ("unknown machine", "stop_machine", {"machine_id": "M99"}, "unknown machine"),
        ]
        before = database.get_orders(["active", "planned", "done", "cancelled"])
        for label, tool, arguments, expected in cases:
            result = run_tool(tool, arguments, context)
            check(f"weird input: {label}", expected in result.get("error", ""), result)
        check("no weird input changed the orders",
              database.get_orders(["active", "planned", "done", "cancelled"]) == before)


def _three_orders(context: AgentContext) -> None:
    for name, units, deadline in (("أبو محمد", 400, "2026-12-16T18:00"),
                                  ("مخبز السلام", 600, "2026-12-17T12:00"),
                                  ("شركة النور", 900, "2026-12-18T17:00")):
        added = run_tool("add_order", {"name": name, "units": units, "deadline": deadline,
                                       "priority": 2}, context)
        assert added.get("saved"), added


def test_expected_finish_after_stop() -> None:
    with fresh_factory() as context:
        _three_orders(context)
        plan_and_approve(context)
        check("an undelayed queue says nothing new",
              not any("expected_end_at" in j or "waits_for_repair" in j for j in queued_jobs()))
        CLIENT.post("/tick", json={"hours": 2})
        job = next(j for j in queued_jobs() if j["started"])
        machine, name = job["machine_id"], job["order_name"]
        run_tool("stop_machine", {"machine_id": machine}, context)
        status = run_tool("order_status", {"order": name}, context)
        check("no finish is promised while the stop has no end",
              "unknown" in status["expected_finish"] and status["on_time"] != True, status)  # noqa: E712
        CLIENT.post("/tick", json={"hours": 9})
        repaired = run_tool("repair_machine", {"machine_id": machine}, context)
        check("the repair names the delayed order",
              name in [row["order"] for row in repaired["delayed_orders"]], repaired)
        expected = run_tool("order_status", {"order": name}, context)["expected_finish"]
        check("the expected finish counts the lost hours", expected > job["end_at"], expected)
        order_id = job["order_id"]
        for _ in range(60):
            if not any(j["order_id"] == order_id for j in queued_jobs()):
                break
            CLIENT.post("/tick", json={"hours": 1})
        clock = get_json(f"{BASE}/clock")["clock"][:16]
        check("the order really ends at the expected time", clock == expected, (clock, expected))


def test_monthly_report_counts_once() -> None:
    with fresh_factory() as context:
        _three_orders(context)
        plan_and_approve(context)
        CLIENT.post("/tick", json={"hours": 2})
        waiting = next(j for j in queued_jobs() if not j["started"])
        stopped = run_tool("stop_machine", {"machine_id": waiting["machine_id"]}, context)
        assert "replan" in stopped, stopped
        plan_and_approve(context, "replan")
        report = run_tool("monthly_report", {"month": "2026-12"}, context)
        made = {row["name"]: row["units"] for row in report["deliveries"]}
        check("each order is delivered once, whole",
              report["planned_deliveries"] == 3
              and made == {"أبو محمد": 400, "مخبز السلام": 600, "شركة النور": 900}, report)
        energy = report["totals"]["solar_kwh"] + report["totals"]["grid_kwh"]
        power = {m["id"]: m for m in get_json(f"{BASE}/config")["machines"]}
        real = sum(
            power[j["machine_id"]]["power_kw"] * j["units"] / power[j["machine_id"]]["units_per_hour"]
            for j in queued_jobs()
        )
        check("the energy is that of the work really queued", abs(energy - real) < 12, (energy, real))
        with closing(database._connect()) as conn, conn:
            conn.execute("DELETE FROM events")
        old = run_tool("monthly_report", {"month": "2026-12"}, context)
        check("plans replaced before this change count the same", old["totals"] == report["totals"], old)


def test_savings_for_the_same_orders() -> None:
    with fresh_factory() as context:
        _three_orders(context)
        run_tool("add_order", {"name": "مستحيل", "units": 3000, "deadline": "2026-12-16T12:00",
                               "priority": 3}, context)
        plan = run_tool("run_scheduler", {}, context)
        check("the impossible order is left out", len(plan["infeasible"]) == 1, plan["infeasible"])
        check("savings compare the same orders", plan["comparison"]["same_orders"] is True,
              plan["comparison"])


def test_order_left_out_by_a_replan() -> None:
    with fresh_factory() as context:
        _three_orders(context)
        run_tool("update_order", {"order": "شركة النور", "fixed_start": "2026-12-17T08:00"}, context)
        plan_and_approve(context)
        for machine in ("M1", "M2", "M3", "M4"):
            stopped = run_tool("stop_machine", {"machine_id": machine, "start": "2026-12-17T08:00",
                                                "until": "2026-12-17T10:00"}, context)
        check("the replan cannot fit it", stopped["replan"]["cannot_plan"], stopped)
        proposed = run_tool("propose_plan", {"strategy": "replan"}, context)
        message = approval.approve_plan(proposed["plan_id"], http=Http())
        check("the approval says it has no plan", "has no plan now" in message, message)
        status = run_tool("order_status", {"order": "شركة النور"}, context)
        check("it waits for a plan instead of 100% made",
              "not planned yet" in status["summary"] and "percent_done" not in status, status)


def test_cancel_needs_the_exact_name() -> None:
    with fresh_factory() as context:
        for name in ("أبو محمد", "أبو محمد 2"):
            run_tool("add_order", {"name": name, "units": 50, "deadline": "2026-12-18T10:00",
                                   "priority": 2}, context)
        check("the exact name cancels", run_tool("cancel_order", {"order": "طلب أبو محمد"}, context)
              .get("cancelled") is True)
        for tool, arguments in (("cancel_order", {"order": "أبو محمد"}),
                                ("cancel_orders", {"orders": ["أبو محمد"]})):
            again = run_tool(tool, arguments, context)
            check(f"{tool} again does not hit a similar name",
                  "already cancelled" in again.get("error", "") and "أبو محمد 2" in again["error"], again)
        check("the similar order is untouched", len(database.get_orders(["active"])) == 1)


def test_cancel_many_partly_started() -> None:
    with fresh_factory() as context:
        _three_orders(context)
        plan_and_approve(context)
        for _ in range(30):
            CLIENT.post("/tick", json={"hours": 1})
            waiting = {j["order_name"] for j in queued_jobs() if not j["started"]}
            if waiting and len(waiting) < 3:
                break
        names = ["أبو محمد", "مخبز السلام", "شركة النور"]
        open_names = [o["name"] for o in database.get_orders(["planned"])]
        result = run_tool("cancel_orders", {"orders": open_names}, context)
        check("started orders are reported, the others are cancelled",
              set(result["not_cancelled_already_started"]) == set(open_names) - waiting
              and len(result["cancelled_after_approval"]) == len(waiting), (waiting, result))
        assert set(open_names) <= set(names)
        plan_and_approve(context, "replan")
        check("only the unstarted ones were cancelled",
              {o["name"] for o in database.get_orders(["cancelled"])} == waiting)


def test_cancel_orders_of_two_plans() -> None:
    with fresh_factory() as context:
        _three_orders(context)
        plan_and_approve(context)
        run_tool("add_order", {"name": "جديد", "units": 200, "deadline": "2026-12-19T17:00",
                               "priority": 2}, context)
        plan_and_approve(context)
        first = run_tool("cancel_orders", {"orders": ["شركة النور", "جديد"]}, context)
        check("one plan now, the other next", first.get("cancel_next") == ["شركة النور"], first)
        plan_and_approve(context, "replan")
        second = run_tool("cancel_orders", {"orders": first["cancel_next"]}, context)
        check("the next step cancels the rest", "error" not in second and "cancel_next" not in second, second)


def test_change_a_stop() -> None:
    with fresh_factory() as context:
        run_tool("stop_machine", {"machine_id": "M1", "until": "2026-12-16T12:00"}, context)
        longer = run_tool("stop_machine", {"machine_id": "M1", "until": "2026-12-16T16:00"}, context)
        check("a running stop gets a new end", longer.get("stopped_until") == "2026-12-16T16:00", longer)
        check("it is still one stop", len(get_json(f"{BASE}/downtime")["downtime"]) == 1)
        run_tool("stop_machine", {"machine_id": "M2", "start": "2026-12-17T08:00",
                                  "until": "2026-12-17T12:00"}, context)
        plain = run_tool("repair_machine", {"machine_id": "M2"}, context)
        check("a repair never drops a planned stop by itself", "not stopped now" in plain.get("error", ""), plain)
        called_off = run_tool("repair_machine", {"machine_id": "M2", "cancel_planned_stop": True}, context)
        check("a planned stop can be called off", "error" not in called_off
              and len(get_json(f"{BASE}/downtime")["downtime"]) == 1, called_off)


def test_past_times_and_start_edits() -> None:
    with fresh_factory() as context:
        _three_orders(context)
        for field, value in (("deadline", "2026-12-15T10:00"), ("fixed_start", "2026-12-16T06:00")):
            result = run_tool("update_order", {"order": "شركة النور", field: value}, context)
            check(f"an update to a past {field} is refused", "already passed" in result.get("error", ""), result)
        run_tool("run_scheduler", {}, context)
        plan_id = run_tool("propose_plan", {}, context)["plan_id"]
        run_tool("update_order", {"order": "شركة النور", "fixed_start": "2026-12-18T10:00"}, context)
        message = approval.approve_plan(plan_id, http=Http(), lang="ar")
        check("a plan made before a start edit is refused", "تغيّر بعد ما انعملت" in message, message)
        run_tool("run_scheduler", {}, context)
        plan_id = run_tool("propose_plan", {}, context)["plan_id"]
        CLIENT.post("/tick", json={"hours": 12})
        message = approval.approve_plan(plan_id, http=Http(), lang="ar")
        check("a plan approved too late fails in plain Arabic",
              "مرق" in message and "HTTP" not in message and "ORD-" not in message, message)


def test_started_order_after_a_replacement() -> None:
    def start_then_replace(context: AgentContext) -> str:
        _three_orders(context)
        plan_and_approve(context)
        for _ in range(40):
            CLIENT.post("/tick", json={"hours": 1})
            jobs = queued_jobs()
            waiting = {j["order_id"] for j in jobs if not j["started"]}
            running = [j for j in jobs if j["started"] and j["order_id"] not in waiting]
            if running and waiting:
                break
        other = next(j["order_name"] for j in jobs if j["order_id"] in waiting)
        run_tool("update_order", {"order": other, "priority": 3}, context)
        plan_and_approve(context, "replan")
        return running[0]["order_name"]

    with fresh_factory() as context:
        name = start_then_replace(context)
        CLIENT.post("/tick", json={"hours": 24})
        done = [row["name"] for row in agent.sync_finished_orders(context)]
        check("an order finished under a replaced plan is done", name in done, (name, done))
    with fresh_factory() as context:
        name = start_then_replace(context)
        agent.reconcile_with_controller(context)
        check("without a reset the started order stays planned",
              name in [o["name"] for o in database.get_orders(["planned"])])
        CLIENT.post("/reset", json={"clock": START})
        agent.reconcile_with_controller(context)
        check("after a reset every order can be planned again",
              len(database.get_orders(["active"])) == 3, database.get_orders(["planned"]))


def test_more_units_shows_the_whole_order() -> None:
    with fresh_factory() as context:
        run_tool("add_order", {"name": "أبو محمد", "units": 400, "deadline": "2026-12-16T19:00",
                               "priority": 2}, context)
        plan_and_approve(context)
        while not any(j["started"] for j in queued_jobs()):
            CLIENT.post("/tick", json={"hours": 1})
        run_tool("update_order", {"order": "أبو محمد", "units": 600}, context)
        plan_id = run_tool("propose_plan", {"strategy": "replan"}, context)["plan_id"]
        plan = database.get_plan(plan_id)
        card = approval.format_plan_card(plan_id, plan, lang="ar")
        check("the card shows the whole order", "600 وحدة، بيخلص" in card, card)
        approval.approve_plan(plan_id, http=Http())
        last = max(j["end_at"] for j in queued_jobs())
        check("the card's finish is when the whole order ends",
              plan["orders"][0]["finish_at"] == last, (plan["orders"], last))
        row = run_tool("monthly_report", {"month": "2026-12"}, context)["deliveries"]
        check("the report says the same", [(r["units"], r["finish_at"]) for r in row] == [(600, last)], row)


def main() -> None:
    test_names()
    test_start_times()
    test_more_units_after_start()
    test_lock()
    test_machine_stop_and_repair()
    test_paused_job_waits()
    test_status_explain_and_done()
    test_reject_reason_message()
    test_notices()
    test_weather_messages()
    test_what_if()
    test_weird_inputs()
    test_expected_finish_after_stop()
    test_monthly_report_counts_once()
    test_savings_for_the_same_orders()
    test_order_left_out_by_a_replan()
    test_cancel_needs_the_exact_name()
    test_cancel_many_partly_started()
    test_cancel_orders_of_two_plans()
    test_change_a_stop()
    test_past_times_and_start_edits()
    test_started_order_after_a_replacement()
    test_more_units_shows_the_whole_order()
    print("\nAll feature tests passed.")


if __name__ == "__main__":
    main()
