"""Tests for the solar forecast-change notice, drafts, and priorities.

Run from the project root:

    python src/test_forecast.py

No live API key, internet, or controller is needed: the controller is a
stub, the solar curve is fixed, and the database is temporary.
"""

from __future__ import annotations

import os
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

import agent
import approval
import database
import forecast_watch
import scheduler
import solar
from agent import run_tool
from test_agent import FACTORY, TARIFF, FakeClient, FakeResponse, check, make_context, temp_db, text, tool_use

CLOCK = "2026-12-16T08:00"
SUN_KW = 5.0  # Below every machine's power, so solar loss scales with the event percent.


def low_curve(date_str, peak_kw=80.0, loss_factor=0.8, force_refresh=False):
    curve = solar.SolarCurve(
        [{"time": f"{date_str}T{h:02d}:00", "solar_kw": SUN_KW if 9 <= h < 16 else 0.0} for h in range(24)]
    )
    curve.source = "test"
    return curve


def high_curve(date_str, peak_kw=80.0, loss_factor=0.8, force_refresh=False):
    """The raw forecast doubles after the plan was approved."""
    curve = solar.SolarCurve(
        [{"time": f"{date_str}T{h:02d}:00", "solar_kw": 2 * SUN_KW if 9 <= h < 16 else 0.0}
         for h in range(24)]
    )
    curve.source = "test"
    return curve


def fallback_curve(date_str, peak_kw=80.0, loss_factor=0.8, force_refresh=False):
    curve = solar.SolarCurve([{"time": f"{date_str}T{h:02d}:00", "solar_kw": 0.0} for h in range(24)])
    curve.source = "fallback"
    return curve


class Factory:
    """A tiny controller stub: clock, queue, weather events, approvals."""

    def __init__(self):
        self.clock = CLOCK
        self.queue: list[dict] = []
        self.events: list[dict] = []
        self.known_plans: set[str] = set()

    def get_json(self, url: str, timeout: float = 10.0) -> dict:
        if url.endswith("/clock"):
            return {"clock": self.clock}
        if url.endswith("/config"):
            return FACTORY
        if url.endswith("/weather/events"):
            return {"events": [dict(e) for e in self.events]}
        if url.endswith("/meter"):
            return {"load_kw": 0, "solar_kw": 0, "grid_kw": 0}
        if "/approvals?plan_id=" in url:
            plan = url.split("plan_id=")[1]
            return {"approvals": [{"approval_id": "APR", "plan_id": plan}] if plan in self.known_plans else []}
        if url.endswith("/schedule"):
            return {"clock": self.clock,
                    "machines": [{"id": "ALL", "status": "scheduled", "current": None, "queue": self.queue}]}
        raise AssertionError(f"unexpected URL {url}")

    def context(self, **overrides):
        values = {"get_json": self.get_json, "solar_curve": low_curve}
        values.update(overrides)
        return make_context(**values)

    def event(self, number: int, percent: float, start: str = "2026-12-16T00:00", end: str = "2026-12-20T00:00"):
        self.events.append({"id": f"EV-{number}", "start": start, "end": end, "percent": percent})


def approve_plan_for(factory: Factory, orders: list[tuple]) -> str:
    """Save orders, plan them, and mark the plan approved and queued."""
    for order_id, units, deadline, priority in orders:
        database.save_order(order_id, units, deadline, priority)
    context = factory.context()
    run_tool("run_scheduler", {}, context)
    plan_id = run_tool("propose_plan", {}, context)["plan_id"]
    database.set_plan_status(plan_id, "scheduled", approval_id=f"APR-{plan_id}")
    for order_id, *_ in orders:
        database.update_order_status(order_id, "planned")
    plan = database.get_plan(plan_id)
    factory.queue[:] = [q for q in factory.queue if q.get("plan_id") != plan_id]
    factory.queue.extend(dict(job, plan_id=plan_id, started=False) for job in plan["jobs"])
    factory.known_plans.add(plan_id)
    return plan_id


class FakeHttp:
    """Approval HTTP double: GET weather events, POST approve and schedule."""

    def __init__(self, factory: Factory):
        self.factory = factory
        self.posts: list[dict] = []

    class Reply:
        def __init__(self, status: int, body: dict):
            self.status_code = status
            self._body = body

        def json(self):
            return self._body

    def get(self, url, timeout=None):
        return self.Reply(200, {"events": self.factory.events})

    def post(self, url, json=None, headers=None, timeout=None):
        self.posts.append({"url": url, "json": json})
        if "/approve/" in url:
            return self.Reply(200, {"approved": True})
        return self.Reply(200, {"scheduled": True, "clock": self.factory.clock, "cancelled_jobs": 1})


def pending() -> list:
    return database.list_plans(["pending_approval"])


def main() -> None:
    os.environ["MANAGER_KEY"] = "test-key"

    # 1. Constants.
    check("the threshold is 10%", forecast_watch.THRESHOLD == 0.10)
    check("drafts are reused for 30 minutes", forecast_watch.REUSE_WINDOW_MINUTES == 30)
    check("priority weights are 10/3/1", forecast_watch.PRIORITY_WEIGHTS == {1: 10, 2: 3, 3: 1})

    # 2. A qualifying event sends exactly one notice: no card, no pending
    #    plan, no queue change.
    with temp_db():
        factory = Factory()
        plan_id = approve_plan_for(factory, [("ORD-A", 300, "2026-12-18T17:00", 1)])
        queue_before = [dict(job) for job in factory.queue]
        factory.event(1, 30)
        change = [{"revision": 5, "kind": "weather", "detail": "weather event EV-1 added"}]
        alerts = agent.react_to_changes(change, factory.context())
        check("one notice for a 70% solar loss", len(alerts) == 1 and alerts[0]["kind"] == "forecast_notice", alerts)
        notice = alerts[0]
        check("no pending plan after the notice", pending() == [])
        check("the queue did not change", factory.queue == queue_before)
        check("the draft is stored but is not a plan",
              database.get_draft(notice["draft_id"])["status"] == "draft"
              and database.get_plan(notice["draft_id"]) is None)
        message = notice["message"]
        lines = message.splitlines()
        check("the notice starts with the required line",
              lines[0] == f"The solar forecast changed for approved plan {plan_id}.", lines[0])
        check("the notice ends with the required line",
              lines[-1] == "Ask me to propose it if you want the plan card.", lines[-1])
        check("the notice shows the three rows",
              all(label in message for label in ("Old plan:", "If we stay on the current plan:", "New plan:")), message)
        check("each row shows cost, CO2, solar, grid, on time, late",
              all(word in lines[2] for word in ("JOD", "CO2", "solar", "grid", "on time", "late")), lines[2])
        check("no event window, event id, or percent", "EV-" not in message and "%" not in message
              and "2026-12-16T00:00" not in message, message)
        check("no plan ID for the new plan", message.count("PLAN-") == 1, message)
        check("the same change is not repeated",
              agent.react_to_changes(change, factory.context()) == []
              and agent.monitor_approved_plans(factory.context()) == [])

    # 3. 9.9% loss is silent; exactly 10% triggers.
    with temp_db():
        factory = Factory()
        approve_plan_for(factory, [("ORD-A", 300, "2026-12-18T17:00", 1)])
        factory.event(1, 90.1)
        check("a 9.9% loss is silent", forecast_watch.detect(factory.context(), "event") is None)
        factory.events.clear()
        factory.event(2, 90)
        det = forecast_watch.detect(factory.context(), "event")
        check("exactly 10% loss triggers", det is not None
              and det["new_solar"] == round(det["old_solar"] * 0.9, 2), det and (det["old_solar"], det["new_solar"]))

    # 4. Silent cases: increase, outside usable hours, no approved plan,
    #    no unstarted jobs, forecast unavailable.
    with temp_db():
        factory = Factory()
        factory.event(1, 10)
        check("no approved plan is silent", forecast_watch.check_for_notice(factory.context(), "event") is None)
        factory.events.clear()
        approve_plan_for(factory, [("ORD-A", 300, "2026-12-18T17:00", 1)])
        factory.event(2, 200)
        check("a solar increase is silent", forecast_watch.check_for_notice(factory.context(), "event") is None)
        factory.events.clear()
        # The raw forecast later doubles; a 70% event still leaves more solar
        # than the plan was approved with, so it is not a decrease.
        factory.event(6, 70)
        check("an event is compared with the forecast at approval",
              forecast_watch.detect(factory.context(solar_curve=high_curve), "event") is None)
        factory.events.clear()
        factory.event(3, 10, "2026-12-25T08:00", "2026-12-26T08:00")
        check("an event after every deadline is silent",
              forecast_watch.check_for_notice(factory.context(), "event") is None)
        factory.events.clear()
        factory.event(4, 10, "2026-12-16T20:00", "2026-12-17T06:00")
        check("an event outside working hours is silent",
              forecast_watch.check_for_notice(factory.context(), "event") is None)
        factory.events.clear()
        factory.event(5, 10)
        check("a missing forecast is silent, nothing invented",
              forecast_watch.check_for_notice(factory.context(solar_curve=fallback_curve), "event") is None
              and database.latest_draft() is None)
        for job in factory.queue:
            job["started"] = True
        check("no unstarted jobs is silent", forecast_watch.check_for_notice(factory.context(), "event") is None)

    # 5. Rows: old = stored totals; committed work fixed at original values.
    with temp_db():
        factory = Factory()
        plan_id = approve_plan_for(factory, [("ORD-A", 300, "2026-12-17T17:00", 1),
                                              ("ORD-B", 600, "2026-12-18T17:00", 2)])
        plan = database.get_plan(plan_id)
        jobs = plan["jobs"]
        check("the plan has several jobs", len(jobs) >= 2, jobs)
        factory.queue[0]["started"] = True  # committed work
        factory.event(1, 20)
        det = forecast_watch.detect(factory.context(), "event")
        report, draft = forecast_watch.build_report(det, factory.context())
        rows = report["rows"]
        totals = plan["totals"]
        check("the old row is the plan exactly as approved",
              rows["old_plan"] == {k: totals[k] for k in forecast_watch.ROW_FIELDS}, rows["old_plan"])
        started_key = forecast_watch._job_key(factory.queue[0])
        index = next(i for i, j in enumerate(jobs) if forecast_watch._job_key(j) == started_key)

        def solar_of(forecast):
            labelled = [dict(job, order_id=f"#{i}") for i, job in enumerate(jobs)]
            metrics = scheduler._energy_metrics(labelled, FACTORY, forecast, scheduler.tariff_for_class(
                TARIFF, FACTORY["tariff_class"]), set())
            return [metrics[f"#{i}"]["solar_kwh"] for i in range(len(jobs))]

        original = solar_of(plan["forecast_at_plan"])
        latest = solar_of(det["new_fc"])
        expected = round(original[index] + sum(latest[i] for i in range(len(jobs)) if i != index), 2)
        check("stay = committed at original values + unstarted under the new forecast",
              rows["stay"]["solar_kwh"] == expected, (rows["stay"], expected))
        check("stay keeps the plan's on-time and late counts",
              (rows["stay"]["on_time"], rows["stay"]["late"]) == (totals["on_time"], totals["late"]))
        check("the new plan keeps the committed job's solar",
              rows["new_plan"]["solar_kwh"] >= round(original[index], 2), rows["new_plan"])
        check("the draft replaces the approved plan's unstarted jobs",
              draft["replaces_plan_id"] == plan_id and started_key not in
              {forecast_watch._job_key(j) for j in draft["jobs"]}, draft["jobs"])

    # 5b. Delayed and unschedulable details.
    with temp_db():
        database.save_order("ORD-12", 100, "2026-12-16T17:00", 1)
        database.save_order("ORD-13", 100, "2026-12-16T17:00", 2)
        plan = {"orders": [
            {"id": "ORD-12", "deadline": "2026-12-16T17:00", "finish_at": "2026-12-16T12:00", "status": "on_time"},
            {"id": "ORD-13", "deadline": "2026-12-16T17:00", "finish_at": "2026-12-16T12:00", "status": "on_time"},
        ]}
        candidate = {"orders": [{"id": "ORD-12", "finish_at": "2026-12-16T20:00"}],
                     "infeasible": [{"order_id": "ORD-13", "reason": "not enough machine-hours"}]}
        outcome = forecast_watch._whole_plan_orders(plan, {"ORD-12", "ORD-13"}, candidate, {})
        check("late and unschedulable are counted separately",
              outcome["late"] == 1 and outcome["on_time"] == 0 and len(outcome["unschedulable"]) == 1, outcome)
        check("the delayed detail has the exact format",
              forecast_watch.delayed_line(outcome["delayed"][0])
              == "ORD-12 · P1 · deadline 2026-12-16T17:00 · finishes 2026-12-16T20:00 · 3h late",
              outcome["delayed"])
        check("the weighted late count uses priority weights", outcome["weighted_late"] == 10, outcome)
        report = {"plan_id": "PLAN-12345678", "rows": {
            name: {"cost_jod": 1.0, "co2_kg": 2.0, "solar_kwh": 3.0, "grid_kwh": 4.0, "on_time": 1, "late": 0}
            for name in ("old_plan", "stay", "new_plan")},
            "delayed": outcome["delayed"], "unschedulable": outcome["unschedulable"], "staying_is_better": True}
        text_en = forecast_watch.fallback_notice(report)
        check("the fallback lists delayed orders under the new plan",
              "Delayed orders in the new plan:\n- ORD-12 · P1" in text_en, text_en)
        check("the fallback lists unschedulable orders separately with the reason",
              "Orders that cannot be scheduled:\n- ORD-13 · P2 · deadline 2026-12-16T17:00: not enough machine-hours"
              in text_en, text_en)
        check("the fallback passes the notice validator",
              forecast_watch.valid_agent_notice(text_en, report), text_en)
        check("a worse new plan: staying is said to be better and the new row stays",
              "Staying on the current plan is better." in text_en and "New plan:" in text_en, text_en)
        report.update(delayed=[], unschedulable=[], staying_is_better=False)
        check("no delays are said plainly", "No orders are delayed." in forecast_watch.fallback_notice(report))

    # 6. Ranking: unschedulable, weighted late, late hours, grid, cost, CO2.
    def ranking(**values):
        base = {"unschedulable": 0, "weighted_late": 0, "late_hours": 0, "grid_kwh": 10.0,
                "cost_jod": 1.0, "co2_kg": 5.0}
        base.update(values)
        return base

    pairs = [
        ("fewer unschedulable beats fewer late", ranking(unschedulable=0, weighted_late=30), ranking(unschedulable=1)),
        ("weighted late beats late hours", ranking(weighted_late=3, late_hours=20), ranking(weighted_late=10, late_hours=1)),
        ("late hours beat grid", ranking(late_hours=1, grid_kwh=99.0), ranking(late_hours=2, grid_kwh=1.0)),
        ("grid beats cost", ranking(grid_kwh=5.0, cost_jod=9.0), ranking(grid_kwh=6.0, cost_jod=0.1)),
        ("cost beats CO2", ranking(cost_jod=1.0, co2_kg=99.0), ranking(cost_jod=2.0, co2_kg=0.0)),
    ]
    for label, better, worse in pairs:
        check(f"ranking: {label}", forecast_watch.rank_key(better, "b") < forecast_watch.rank_key(worse, "a"))
    check("ranking ties break on the option id",
          forecast_watch.rank_key(ranking(), "a") < forecast_watch.rank_key(ranking(), "b"))
    check("two late priority 3 orders weigh less than one priority 2",
          2 * forecast_watch.priority_weight(3) < forecast_watch.priority_weight(2))
    check("a legacy priority above 3 is weighted as 3", forecast_watch.priority_weight(7, "ORD-old") == 1)

    # 7. A new plan worse than staying is reported as such.
    with temp_db():
        factory = Factory()
        approve_plan_for(factory, [("ORD-A", 300, "2026-12-18T17:00", 1)])
        factory.event(1, 30)
        det = forecast_watch.detect(factory.context(), "event")
        real = forecast_watch._candidates

        def worse_candidates(det, context):
            options = real(det, context)
            option, plan = options[0]
            plan = dict(plan, totals=dict(plan["totals"], grid_kwh=9999.0, cost_jod=999.0))
            return [(option, plan)]

        forecast_watch._candidates = worse_candidates
        try:
            report, _ = forecast_watch.build_report(det, factory.context())
        finally:
            forecast_watch._candidates = real
        check("staying is better when the new plan draws more grid", report["staying_is_better"] is True, report)
        check("the new row is still shown", report["rows"]["new_plan"]["grid_kwh"] > 9000, report["rows"])

    # 8. Ignore, restart, and a new qualifying event.
    with temp_db():
        factory = Factory()
        approve_plan_for(factory, [("ORD-A", 300, "2026-12-18T17:00", 1)])
        factory.event(1, 30)
        check("a change before startup is skipped", forecast_watch.prime(factory.context()) is True)
        change = [{"revision": 9, "kind": "weather", "detail": "x"}]
        check("the backlog is not reported after a restart",
              agent.react_to_changes(change, factory.context()) == []
              and agent.monitor_approved_plans(factory.context()) == [])
        factory.event(2, 10)
        first = agent.react_to_changes(change, factory.context())
        check("a new qualifying event sends a new notice", len(first) == 1, first)
        check("ignoring it does not repeat it",
              agent.react_to_changes(change, factory.context()) == []
              and agent.monitor_approved_plans(factory.context()) == [])
        approval.reject_draft(first[0]["draft_id"])
        check("rejecting it does not repeat it either", agent.monitor_approved_plans(factory.context()) == [])

    # 9-11. Proposal on request, approve, reject, recompute.
    with temp_db():
        factory = Factory()
        plan_id = approve_plan_for(factory, [("ORD-A", 300, "2026-12-18T17:00", 1)])
        factory.event(1, 30)
        notice = forecast_watch.check_for_notice(factory.context(), "event")
        draft_id = notice["draft_id"]
        stored = database.get_draft(draft_id)

        client = FakeClient([
            FakeResponse([tool_use("propose_forecast_replan")]),
            FakeResponse([text("Here is the card.")]),
        ])
        result = agent.ask_agent(5, "propose it", client=client, context=factory.context())
        check("asking within 30 minutes reuses the exact draft", result["pending_draft_id"] == draft_id, result)
        check("the draft is unchanged", database.get_draft(draft_id)["plan"] == stored["plan"])
        check("no pending plan exists before Approve", pending() == [] and result["pending_plan_id"] is None)
        card = approval.format_draft_card(database.get_draft(draft_id))
        check("the card is a proposal without IDs", "Proposed replacement" in card and "PLAN-" not in card and draft_id not in card, card)

        expired = approval.approve_draft(draft_id, http=FakeHttp(factory), revision=lambda d: "other")
        check("a new forecast revision blocks the approval",
              "forecast changed" in expired and database.get_draft(draft_id)["status"] == "expired"
              and pending() == [] and database.get_plan_record(plan_id)["status"] == "scheduled", expired)

        reproposed = run_tool("propose_forecast_replan", {}, factory.context())
        new_id = reproposed["draft_id"]
        check("an expired draft is recomputed", new_id != draft_id and reproposed["reused"] is False, reproposed)
        rejected = approval.reject_draft(new_id)
        check("reject discards the draft and changes nothing",
              database.get_draft(new_id)["status"] == "rejected" and pending() == []
              and database.get_plan_record(plan_id)["status"] == "scheduled", rejected)

        fresh = run_tool("propose_forecast_replan", {}, factory.context())
        http = FakeHttp(factory)
        outcome = approval.approve_draft(fresh["draft_id"], http=http, revision=lambda d: d["forecast_revision"])
        promoted = database.get_draft(fresh["draft_id"])
        new_plan = database.get_plan_record(promoted["plan_id"])
        check("Approve creates the plan and schedules it",
              promoted["status"] == "approved" and new_plan["status"] == "scheduled", (outcome, promoted))
        check("the exact stored draft is sent and replaces the old plan",
              http.posts[1]["json"]["plan"]["jobs"] == promoted["plan"]["jobs"]
              and http.posts[1]["json"]["plan"]["replaces_plan_id"] == plan_id, http.posts)
        check("the old plan's unstarted jobs are withdrawn",
              database.get_plan_record(plan_id)["status"] == "replaced" and "withdrawn" in outcome, outcome)
        check("a second click changes nothing",
              "already approved" in approval.approve_draft(fresh["draft_id"], http=FakeHttp(factory)))

    with temp_db():
        factory = Factory()
        approve_plan_for(factory, [("ORD-A", 300, "2026-12-18T17:00", 1)])
        factory.event(1, 30)
        notice = forecast_watch.check_for_notice(factory.context(), "event")
        later = forecast_watch.propose_draft(factory.context(), now=datetime.now() + timedelta(minutes=31))
        check("after 30 minutes the plan is recomputed and the reason given",
              later["reused"] is False and later["draft_id"] != notice["draft_id"]
              and any("30 minutes" in item for item in later["what_changed"]), later)
        check("the older draft is superseded", database.get_draft(notice["draft_id"])["status"] == "superseded")
        factory.clock = "2026-12-16T09:00"
        same = forecast_watch.propose_draft(factory.context())
        check("a clock change alone does not force a recomputation", same["reused"] is True, same)
        factory.event(2, 20)
        changed = forecast_watch.propose_draft(factory.context())
        check("a new forecast revision recomputes and says so",
              changed["reused"] is False and any("forecast changed" in item for item in changed["what_changed"]),
              changed)

    # 12. Priorities 1, 2, 3 only.
    with temp_db():
        refused = run_tool("add_order", {"order_id": "ORD-P", "units": 10, "deadline": "2026-12-18T17:00",
                                         "priority": 4}, make_context())
        check("add_order refuses priority 4", "1 (urgent), 2 (normal), or 3 (low)" in refused.get("error", ""), refused)
        run_tool("add_order", {"order_id": "ORD-P", "units": 10, "deadline": "2026-12-18T17:00", "priority": 3},
                 make_context())
        refused = run_tool("update_order", {"order_id": "ORD-P", "priority": 0}, make_context())
        check("update_order refuses priority 0", "error" in refused and database.get_order("ORD-P")["priority"] == 3)
        for bad in (4, 0, -1, 2.5):
            try:
                database.save_order(f"ORD-{bad}", 10, "2026-12-18T17:00", bad)
                ok = False
            except ValueError:
                ok = True
            check(f"the database refuses priority {bad}", ok)
        try:
            database.update_order("ORD-P", priority=5)
            ok = False
        except ValueError:
            ok = True
        check("database.update_order refuses priority 5", ok)
        schema = {tool["name"]: tool for tool in agent.TOOL_SCHEMAS}
        check("the tool schemas allow 1, 2, 3 only",
              schema["add_order"]["input_schema"]["properties"]["priority"]["enum"] == [1, 2, 3]
              and schema["update_order"]["input_schema"]["properties"]["priority"]["enum"] == [1, 2, 3])
        check("the priority guide says only 1, 2, or 3", "only 1, 2, or 3" in approval.PRIORITY_GUIDE)
        # A legacy row above 3 is not rewritten.
        with closing(sqlite3.connect(database.get_db_path())) as conn:
            conn.execute("INSERT INTO orders (id, units, deadline, priority, status, created_at) VALUES ('ORD-OLD', 10, '2026-12-18T17:00', 5, 'active', '2026-01-01T00:00:00')")
            conn.commit()
        check("a legacy priority is kept as it is", database.get_order("ORD-OLD")["priority"] == 5)

    # 13. Only the latest approved plan is used.
    with temp_db():
        factory = Factory()
        older = approve_plan_for(factory, [("ORD-A", 300, "2026-12-17T17:00", 1)])
        newer = approve_plan_for(factory, [("ORD-B", 300, "2026-12-19T17:00", 2)])
        with closing(sqlite3.connect(database.get_db_path())) as conn:
            conn.execute("UPDATE plans SET updated_at = '2026-01-01T00:00:00' WHERE id = ?", (older,))
            conn.commit()
        check("the latest approved plan is the newest approval", database.latest_approved_plan()["plan_id"] == newer)
        factory.event(1, 10, "2026-12-16T00:00", "2026-12-21T00:00")
        notice = forecast_watch.check_for_notice(factory.context(), "event")
        check("the notice is about the latest plan only",
              notice is not None and notice["plan_id"] == newer and older not in notice["message"], notice)

    # 14. The automatic notice never proposes.
    names = {tool["name"] for tool in agent.TOOL_SCHEMAS if tool["name"] in agent.NOTICE_TOOLS}
    check("the notice writer has read-only tools", not names & {"propose_plan", "propose_forecast_replan",
                                                                 "add_order", "update_order", "cancel_order"})
    check("the system prompt forbids proposing on the notice",
          "Never call\n  propose_plan or propose_forecast_replan on it" in agent.SYSTEM_PROMPT)
    check("the prompt no longer mentions a solar slider or manual override",
          "slider" not in agent.SYSTEM_PROMPT.lower() and "manual override" not in agent.SYSTEM_PROMPT.lower())
    with temp_db():
        report = {"plan_id": "PLAN-abcdef12", "clock": CLOCK, "rows": {
            name: {"cost_jod": 1.25, "co2_kg": 2.5, "solar_kwh": 30.0, "grid_kwh": 4.75, "on_time": 2, "late": 0}
            for name in ("old_plan", "stay", "new_plan")},
            "delayed": [], "unschedulable": [], "staying_is_better": False}
        row = report["rows"]["old_plan"]
        figures = (
            f"cost {row['cost_jod']} JOD | CO2 {row['co2_kg']} kg | solar {row['solar_kwh']} kWh | "
            f"grid {row['grid_kwh']} kWh | on time {row['on_time']}, late {row['late']}"
        )
        complete = (
            "The solar forecast changed for approved plan PLAN-abcdef12.\n"
            f"Old plan: {figures}\n"
            f"If we stay on the current plan: {figures}\n"
            f"New plan: {figures}\n"
            "No orders are delayed.\n"
            "Ask me to propose it if you want the plan card."
        )
        sneaky = FakeClient([
            FakeResponse([tool_use("propose_plan", {"strategy": "replan"})]),
            FakeResponse([text(complete)]),
        ])
        written = forecast_watch.write_notice(7, report, client=sneaky)
        tool_reply = sneaky.messages.calls[1]["messages"][-1]["content"][0]["content"]
        check("a proposal attempt during the notice is refused", "not available" in tool_reply, tool_reply)
        check("the complete agent wording is used and no plan is pending",
              written == complete and pending() == [], written)
        check("the notice is in the conversation", database.get_chat_history(7)[-1]["text"] == written)
        incomplete = FakeClient([FakeResponse([text(
            "The solar forecast changed for approved plan PLAN-abcdef12.\n"
            f"Old plan: {figures}\nNo orders are delayed.\n"
            "Ask me to propose it if you want the plan card."
        )])])
        partial = forecast_watch.write_notice(7, report, client=incomplete)
        check("an incomplete notice falls back to all three rows",
              "If we stay on the current plan:" in partial and "New plan:" in partial, partial)
        bad_count = complete.replace("on time 2, late 0", "on time 99, late 0")
        count_inventor = FakeClient([FakeResponse([text(bad_count)])])
        safe_count = forecast_watch.write_notice(7, report, client=count_inventor)
        check("invented integer counts fall back to the Python notice",
              "99" not in safe_count and "on time 2" in safe_count, safe_count)
        inventor = FakeClient([FakeResponse([text("The solar forecast changed for approved plan PLAN-abcdef12.\n"
                                                  "It will cost 9.99 JOD more.")])])
        safe = forecast_watch.write_notice(7, report, client=inventor)
        check("invented numbers fall back to the Python notice", "9.99" not in safe and "Old plan:" in safe, safe)
        leaky = FakeClient([FakeResponse([text("PLAN-abcdef12: event EV-1 at 30%.")])])
        check("event details fall back too", "EV-1" not in forecast_watch.write_notice(7, report, client=leaky))

        class Broken:
            class messages:
                @staticmethod
                def create(**kwargs):
                    raise RuntimeError("offline")

        check("an agent failure sends the deterministic fallback",
              forecast_watch.write_notice(7, report, client=Broken()) == forecast_watch.fallback_notice(report))

    # 15. The notice follows the manager's language.
    with temp_db():
        check("English by default", forecast_watch.manager_language(8) == "English")
        database.add_chat_message(8, "user", "شو وضع الخطة؟")
        check("Arabic after an Arabic message", forecast_watch.manager_language(8) == "Arabic")
        arabic = forecast_watch.write_notice(8, report, client=Broken())
        check("the Arabic fallback has the same rows",
              arabic.startswith("تغيّرت توقعات الطاقة الشمسية للخطة المعتمدة PLAN-abcdef12.")
              and "1.25" in arabic and "لا يوجد طلبات متأخرة." in arabic, arabic)
        check("the Arabic fallback passes the notice validator",
              forecast_watch.valid_agent_notice(arabic, report, "Arabic"), arabic)
        asked = FakeClient([FakeResponse([text("تغيّرت توقعات الطاقة الشمسية للخطة المعتمدة PLAN-abcdef12.")])])
        forecast_watch.write_notice(8, report, client=asked)
        check("the agent is asked to write in Arabic",
              "Write the notice in Arabic" in asked.messages.calls[0]["messages"][0]["content"])

    print("\nAll forecast-change tests passed.")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as run_directory:
        os.environ["SOLARFLOW_DB"] = str(Path(run_directory) / "run.db")
        database.init_db()
        main()
