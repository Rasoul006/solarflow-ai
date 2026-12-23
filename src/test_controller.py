"""Tests for the fake factory controller.

Run from the project root:

    python src/test_controller.py

The tests use Flask's test client, so you do not need to start the server
in another terminal first. The controller reads MANAGER_KEY on every
request, so the tests set it here instead of needing a real .env file.
"""

import os

from controller import app

client = app.test_client()

MANAGER_KEY = "test-manager-key"
MANAGER_HEADERS = {"X-Manager-Key": MANAGER_KEY}


def check(label, condition, detail=""):
    if condition:
        print(f"PASS  {label}")
    else:
        raise AssertionError(f"FAIL  {label}  {detail}")


def approve(approval_id, plan_id, headers=None):
    return client.post(
        f"/approve/{approval_id}",
        json={"plan_id": plan_id},
        headers=MANAGER_HEADERS if headers is None else headers,
    )


def schedule(approval_id, plan):
    return client.post("/schedule", json={"approval_id": approval_id, "plan": plan})


def job(machine_id, order_id, units, start_at, end_at=None):
    item = {
        "machine_id": machine_id,
        "order_id": order_id,
        "units": units,
        "start_at": start_at,
    }
    if end_at is not None:
        item["end_at"] = end_at
    return item


def used(approval_id):
    items = client.get("/approvals").get_json()["approvals"]
    match = next((item for item in items if item["approval_id"] == approval_id), None)
    return match["used"] if match else None


def main():
    os.environ["MANAGER_KEY"] = MANAGER_KEY

    # -1. The clock starts at the real current hour.
    from datetime import datetime

    start = datetime.fromisoformat(client.get("/clock").get_json()["start"])
    now = datetime.now()
    check(
        "the simulated clock starts at the real current hour",
        start == now.replace(minute=0, second=0, microsecond=0)
        or abs((now - start).total_seconds()) < 7200,
        start,
    )
    client.post("/reset", json={"clock": "2026-12-05T08:00"})

    # 0. The dashboard page is served by the controller.
    response = client.get("/dashboard")
    check("the dashboard link opens the 3D page",
          response.status_code == 302 and response.headers["Location"].endswith("/factory/"), response.headers)
    page = client.get("/factory/")
    check("the 3D page loads", page.status_code == 200 and b"app.js" in page.data, page.status_code)
    script = client.get("/factory/app.js")
    daily = client.get("/static/factory3d-daily/app.js").data
    check("it is the daily version, not the one for the video",
          script.data == daily and daily != client.get("/static/factory3d/app.js").data)
    check("its scripts are served as JavaScript",
          script.status_code == 200 and script.mimetype == "text/javascript", script.mimetype)
    check("it gets live data, not the samples",
          b"LiveFactory" in (live := client.get("/factory/data.js").data) and b"SAMPLE_JOBS" not in live)
    check("the samples stay in the standalone page",
          b"SAMPLE_JOBS" in client.get("/static/factory3d-daily/data.js").data)
    check("the 3D page serves only its own folder", client.get("/factory/../../controller.py").status_code == 404)
    response = client.get("/dashboard/classic")
    check(
        "dashboard page loads",
        response.status_code == 200 and b"SolarFlow" in response.data,
        response.status_code,
    )
    check(
        "dashboard has simulation controls",
        b"Simulation controls" in response.data and b"gotoInput" in response.data
        and b"eventApply" in response.data,
        response.status_code,
    )
    page = response.data.decode("utf-8")
    check(
        "the manual solar slider is gone from the dashboard",
        all(word not in page for word in ("solarSlider", "solarDragging", "manualSolar", "Manual override", '"/solar"')),
    )
    check(
        "the read-only solar display and the forecast sync stay",
        'id="solar"' in page and "/solar/sync" in page,
    )
    check("POST /solar no longer exists", client.post("/solar", json={"kw": 5}).status_code in (404, 405))
    check("POST /solar is not listed", "POST /solar" not in client.get("/").get_json()["routes"])

    # 1. Without MANAGER_KEY the controller cannot enforce approval.
    os.environ.pop("MANAGER_KEY", None)
    response = approve("APR-NOKEY", "PLAN-00000001")
    check("approve without MANAGER_KEY is 503", response.status_code == 503, response.text)
    response = schedule("APR-ANY", {"plan_id": "PLAN-00000001", "jobs": []})
    check("schedule without MANAGER_KEY is 503", response.status_code == 503, response.text)
    os.environ["MANAGER_KEY"] = MANAGER_KEY

    # 2. Approval requires the right header and a plan ID.
    response = client.post("/approve/APR-NOHEADER", json={"plan_id": "PLAN-00000002"})
    check("approve without key header is 403", response.status_code == 403, response.text)
    response = client.post(
        "/approve/APR-BADKEY",
        json={"plan_id": "PLAN-00000002"},
        headers={"X-Manager-Key": "wrong-key"},
    )
    check("approve with wrong key is 403", response.status_code == 403, response.text)
    response = approve("APR-NOPLAN", None)
    check("approve without plan_id is 400", response.status_code == 400, response.text)

    response = approve("APR-OK", "PLAN-0000000a")
    check("valid approval is registered", response.status_code == 200, response.text)
    check("approval starts unused", used("APR-OK") is False, used("APR-OK"))
    check(
        "approvals endpoint shows the plan id",
        any(
            item["approval_id"] == "APR-OK" and item["plan_id"] == "PLAN-0000000a"
            for item in client.get("/approvals").get_json()["approvals"]
        ),
    )
    by_plan = client.get("/approvals?plan_id=PLAN-0000000a").get_json()["approvals"]
    check("approvals can be filtered by plan", [i["approval_id"] for i in by_plan] == ["APR-OK"], by_plan)
    check(
        "an unknown plan has no approvals",
        client.get("/approvals?plan_id=PLAN-unknown").get_json()["approvals"] == [],
    )

    # 3. Scheduling needs an approval and the matching plan ID.
    response = schedule("APR-MISSING", {"plan_id": "PLAN-0000000a", "jobs": []})
    check("schedule without approval is 403", response.status_code == 403, response.text)
    response = schedule("APR-OK", {"plan_id": "PLAN-0000000b", "jobs": []})
    check("plan id mismatch is 400", response.status_code == 400, response.text)
    check("mismatched plan leaves the approval unused", used("APR-OK") is False)

    # 4. A valid plan queues jobs and runs them in order.
    client.post("/reset")
    approve("APR-RUN", "PLAN-0000000c")
    plan = {
        "plan_id": "PLAN-0000000c",
        "jobs": [
            job("M1", "ORD-A", 50, "2026-12-05T08:00", "2026-12-05T09:00"),
            job("M1", "ORD-B", 100, "2026-12-05T09:00", "2026-12-05T11:00"),
        ],
    }
    response = schedule("APR-RUN", plan)
    check("valid plan is scheduled", response.status_code == 200, response.text)
    check("scheduled approval is now used", used("APR-RUN") is True)

    queued = client.get("/schedule").get_json()["machines"]
    m1 = next(item for item in queued if item["id"] == "M1")
    check("queue holds both jobs", len(m1["queue"]) == 2, m1)
    check("first job is current", m1["current"]["order_id"] == "ORD-A", m1)
    check("M1 is running", m1["status"] == "running", m1)

    result = client.post("/tick", json={"hours": 1}).get_json()
    m1 = next(item for item in result["machines"] if item["id"] == "M1")
    check("first job finished", m1["job"] == "ORD-B", m1)
    check(
        "first finish is in history",
        result["history"][-1]["order_id"] == "ORD-A",
        result["history"],
    )

    client.post("/tick", json={"hours": 1})
    client.post("/tick", json={"hours": 1})
    history = client.get("/history").get_json()["history"]
    check(
        "jobs finish in queue order",
        [item["order_id"] for item in history] == ["ORD-A", "ORD-B"],
        history,
    )
    m1 = next(item for item in client.get("/schedule").get_json()["machines"] if item["id"] == "M1")
    check("queue is empty after the run", m1["queue"] == [], m1)
    check("M1 is done", m1["status"] == "done", m1)

    # 5. An approval can be used only once.
    response = schedule("APR-RUN", plan)
    check("replayed approval is 409", response.status_code == 409, response.text)

    # 6. A bad job rejects the whole plan and leaves the approval unused.
    client.post("/reset")
    approve("APR-ATOMIC", "PLAN-0000000d")
    bad_plan = {
        "plan_id": "PLAN-0000000d",
        "jobs": [
            job("M1", "ORD-GOOD", 50, "2026-12-05T08:00"),
            job("M2", "ORD-BAD", 0, "2026-12-05T08:00"),
        ],
    }
    response = schedule("APR-ATOMIC", bad_plan)
    check("one bad job rejects the plan", response.status_code == 400, response.text)
    check("bad plan leaves the approval unused", used("APR-ATOMIC") is False)
    check(
        "bad plan queues nothing",
        all(item["queue"] == [] for item in client.get("/schedule").get_json()["machines"]),
    )
    good_plan = {
        "plan_id": "PLAN-0000000d",
        "jobs": [job("M1", "ORD-GOOD", 50, "2026-12-05T08:00")],
    }
    response = schedule("APR-ATOMIC", good_plan)
    check("the approval still works after a rejected plan", response.status_code == 200, response.text)

    # 7. Jobs must not overlap in the plan or with the existing queue.
    client.post("/reset")
    approve("APR-OVERLAP", "PLAN-0000000e")
    overlapping = {
        "plan_id": "PLAN-0000000e",
        "jobs": [
            job("M1", "ORD-1", 100, "2026-12-05T08:00"),
            job("M1", "ORD-2", 100, "2026-12-05T09:00"),
        ],
    }
    response = schedule("APR-OVERLAP", overlapping)
    check("jobs overlapping inside a plan are 400", response.status_code == 400, response.text)
    check("overlap leaves the approval unused", used("APR-OVERLAP") is False)

    approve("APR-QUEUE1", "PLAN-0000000f")
    schedule(
        "APR-QUEUE1",
        {
            "plan_id": "PLAN-0000000f",
            "jobs": [job("M1", "ORD-Q1", 100, "2026-12-05T08:00")],
        },
    )
    approve("APR-QUEUE2", "PLAN-00000010")
    response = schedule(
        "APR-QUEUE2",
        {
            "plan_id": "PLAN-00000010",
            "jobs": [job("M1", "ORD-Q2", 100, "2026-12-05T09:00")],
        },
    )
    check("job overlapping the queue is 400", response.status_code == 400, response.text)
    check("queued overlap leaves the approval unused", used("APR-QUEUE2") is False)

    # 8. Past starts and times outside work hours are rejected.
    client.post("/reset")
    approve("APR-TIME", "PLAN-00000011")
    response = schedule(
        "APR-TIME",
        {
            "plan_id": "PLAN-00000011",
            "jobs": [job("M2", "ORD-PAST", 70, "2026-12-05T07:00")],
        },
    )
    check("job in the past is 400", response.status_code == 400, response.text)

    response = schedule(
        "APR-TIME",
        {
            "plan_id": "PLAN-00000011",
            "jobs": [job("M2", "ORD-NIGHT", 70, "2026-12-05T22:00")],
        },
    )
    check("job outside work hours is 400", response.status_code == 400, response.text)

    response = schedule(
        "APR-TIME",
        {
            "plan_id": "PLAN-00000011",
            "jobs": [job("M2", "ORD-LATE", 140, "2026-12-05T21:00")],
        },
    )
    check("job ending after work hours is 400", response.status_code == 400, response.text)

    response = schedule(
        "APR-TIME",
        {
            "plan_id": "PLAN-00000011",
            "jobs": [job("M2", "ORD-HALF", 70, "2026-12-05T08:30")],
        },
    )
    check("job not on the hour is 400", response.status_code == 400, response.text)

    response = schedule(
        "APR-TIME",
        {
            "plan_id": "PLAN-00000011",
            "jobs": [
                job("M2", "ORD-END", 70, "2026-12-05T08:00", "2026-12-05T10:00")
            ],
        },
    )
    check("end_at inconsistent with units is 400", response.status_code == 400, response.text)

    # 9. Units must be real positive integers.
    for bad_units in (1.5, "NaN", 0, -5, True):
        response = schedule(
            "APR-TIME",
            {
                "plan_id": "PLAN-00000011",
                "jobs": [job("M2", "ORD-UNITS", bad_units, "2026-12-05T08:00")],
            },
        )
        check(
            f"units {bad_units!r} is rejected",
            response.status_code == 400,
            response.text,
        )
    check("bad units leave the approval unused", used("APR-TIME") is False)

    # 10. Legacy start uses the same approval rules.
    client.post("/reset")
    approve("APR-LEGACY", "PLAN-00000012")
    response = client.post(
        "/machines/M1/start",
        json={
            "approval_id": "APR-LEGACY",
            "plan_id": "PLAN-00000012",
            "order_id": "ORD-TEST",
            "units": 100,
        },
    )
    check("start with approval works", response.status_code == 200, response.text)
    check("legacy start marks the approval used", used("APR-LEGACY") is True)

    response = client.post(
        "/machines/M1/start",
        json={
            "approval_id": "APR-LEGACY",
            "plan_id": "PLAN-00000012",
            "order_id": "ORD-TEST-2",
            "units": 50,
        },
    )
    check("replayed legacy approval is 409", response.status_code == 409, response.text)

    approve("APR-LEGACY2", "PLAN-00000013")
    response = client.post(
        "/machines/M9/start",
        json={
            "approval_id": "APR-LEGACY2",
            "plan_id": "PLAN-00000013",
            "order_id": "ORD-TEST",
            "units": 50,
        },
    )
    check("unknown machine gives 404", response.status_code == 404, response.text)

    # 11. Meter maths: M1 draws 10 kW, solar is 6 kW, so grid is 4 kW. The
    #     meter is set only by /solar/sync in real use; the test sets the
    #     simulated reading directly.
    import controller as controller_state
    controller_state.STATE["solar_kw"] = 6.0
    reading = client.get("/meter").get_json()
    check(
        "meter shows 10 / 6 / 4",
        reading == {"load_kw": 10.0, "solar_kw": 6.0, "grid_kw": 4.0},
        reading,
    )

    # 12. M1 makes 50 units per hour, so 100 units take two hours.
    result = client.post("/tick", json={"hours": 2}).get_json()
    machine = result["machines"][0]
    check("M1 finished after two hours", machine["status"] == "done", machine)
    check("M1 has no units left", machine["remaining"] == 0, machine)
    check("clock is now 10:00", result["clock"] == "2026-12-05T10:00", result["clock"])
    check(
        "history records the real finish time",
        result["history"][-1]["finished_at"] == "2026-12-05T10:00",
        result["history"],
    )
    history = client.get("/history").get_json()["history"]
    check(
        "history endpoint shows the finished job",
        any(item["order_id"] == "ORD-TEST" for item in history),
        history,
    )

    # 13. A legacy job can be scheduled for a future hour.
    client.post("/reset")
    approve("APR-FUTURE", "PLAN-00000014")
    response = client.post(
        "/machines/M2/start",
        json={
            "approval_id": "APR-FUTURE",
            "plan_id": "PLAN-00000014",
            "order_id": "ORD-FUTURE",
            "units": 70,
            "start_at": "2026-12-05T10:00",
        },
    )
    check("future job is accepted", response.status_code == 200, response.text)
    check(
        "future job is scheduled, not running",
        response.get_json()["machine"]["status"] == "scheduled",
        response.get_json(),
    )

    result = client.post("/tick", json={"hours": 2}).get_json()
    machine = result["machines"][1]
    check("scheduled job starts at 10:00", machine["status"] == "running", machine)

    result = client.post("/tick", json={"hours": 1}).get_json()
    machine = result["machines"][1]
    check("scheduled job finishes after one hour", machine["status"] == "done", machine)

    # 14. Reset accepts an optional clock and clears the queues.
    response = client.post("/reset", json={"clock": "2026-12-16T08:00"})
    check(
        "reset can set the demo clock",
        response.get_json()["clock"] == "2026-12-16T08:00",
        response.get_json(),
    )
    check(
        "reset clears the queues",
        all(item["queue"] == [] for item in client.get("/schedule").get_json()["machines"]),
    )

    # 15. Bad clock values are a clear 400, never a server error.
    for label, body in (
        ("non-string clock", {"clock": 123}),
        ("timezone-aware clock", {"clock": "2026-12-16T08:00+02:00"}),
        ("malformed clock", {"clock": "tomorrow"}),
    ):
        response = client.post("/clock", json=body)
        check(f"POST /clock rejects a {label} with 400", response.status_code == 400, response.text)
        response = client.post("/reset", json=body)
        check(f"POST /reset rejects a {label} with 400", response.status_code == 400, response.text)
    check(
        "a rejected clock leaves the clock unchanged",
        client.get("/clock").get_json()["clock"] == "2026-12-16T08:00",
        client.get("/clock").get_json(),
    )

    # 16. An empty plan is refused and does not use up the approval.
    approve("APR-EMPTY", "PLAN-0000000e")
    response = schedule("APR-EMPTY", {"plan_id": "PLAN-0000000e", "jobs": []})
    check("empty plan is 400", response.status_code == 400, response.text)
    check("empty plan leaves the approval unused", used("APR-EMPTY") is False)

    # 17. An empty key header is a 403, not a crash.
    response = client.post(
        "/approve/APR-EMPTYKEY",
        json={"plan_id": "PLAN-0000000f"},
        headers={"X-Manager-Key": ""},
    )
    check("empty key header is 403", response.status_code == 403, response.text)

    # 18. A reset without a clock returns to the last start, not a fixed date.
    client.post("/reset", json={"clock": "2026-12-16T08:00"})
    client.post("/tick", json={"hours": 5})
    response = client.post("/reset")
    check(
        "a bare reset returns to the last start clock",
        response.get_json()["clock"] == "2026-12-16T08:00",
        response.get_json(),
    )
    check(
        "GET /clock reports the start clock",
        client.get("/clock").get_json()["start"] == "2026-12-16T08:00",
        client.get("/clock").get_json(),
    )
    response = client.post("/reset", json={"clock": "now"})
    check(
        "reset to now uses the real current hour",
        response.get_json()["clock"] == datetime.now().replace(minute=0, second=0, microsecond=0).strftime("%Y-%m-%dT%H:%M"),
        response.get_json(),
    )

    # 19. The extended shift (05:00-22:00) is accepted for an approved plan.
    client.post("/reset", json={"clock": "2026-12-16T04:00"})
    approve("APR-SHIFT", "PLAN-00000021")
    response = schedule(
        "APR-SHIFT",
        {
            "plan_id": "PLAN-00000021",
            "jobs": [
                job("M1", "ORD-EARLY", 50, "2026-12-16T05:00"),
                job("M1", "ORD-EVENING", 100, "2026-12-16T20:00"),
            ],
        },
    )
    check("jobs inside the extended shift are queued", response.status_code == 200, response.text)

    # 20. Every queue, start, and finish is written to the command log.
    commands = client.get("/commands").get_json()["commands"]
    check(
        "queued jobs appear in the command log with their plan",
        [(c["command"], c["order_id"], c["plan_id"]) for c in commands]
        == [("QUEUE", "ORD-EARLY", "PLAN-00000021"), ("QUEUE", "ORD-EVENING", "PLAN-00000021")],
        commands,
    )
    client.post("/tick", json={"hours": 2})
    names = [(c["command"], c["order_id"]) for c in client.get("/commands").get_json()["commands"]]
    check(
        "running a job logs START then FINISH",
        names[-2:] == [("START", "ORD-EARLY"), ("FINISH", "ORD-EARLY")],
        names,
    )

    # 21. An approved replacement withdraws the old plan's jobs that have
    #     not started, and keeps started or finished ones.
    approve("APR-REPLACE", "PLAN-00000022")
    response = schedule(
        "APR-REPLACE",
        {
            "plan_id": "PLAN-00000022",
            "replaces_plan_id": "PLAN-00000021",
            "jobs": [job("M1", "ORD-EVENING", 100, "2026-12-16T10:00")],
        },
    )
    check("a replacement plan is queued", response.status_code == 200, response.text)
    check("one unstarted job was withdrawn", response.get_json()["cancelled_jobs"] == 1, response.text)
    queue = client.get("/schedule").get_json()["machines"][0]["queue"]
    check(
        "only the replacement job is left on M1",
        [(j["order_id"], j["start_at"], j["plan_id"]) for j in queue]
        == [("ORD-EVENING", "2026-12-16T10:00", "PLAN-00000022")],
        queue,
    )
    cancelled = [c for c in client.get("/commands").get_json()["commands"] if c["command"] == "CANCEL"]
    check(
        "the withdrawn job is logged as CANCEL",
        len(cancelled) == 1 and cancelled[0]["order_id"] == "ORD-EVENING"
        and "PLAN-00000022" in cancelled[0]["reason"],
        cancelled,
    )

    # 22. Without replaces_plan_id an overlap with a queued job is still refused.
    approve("APR-OVERLAP2", "PLAN-00000023")
    response = schedule(
        "APR-OVERLAP2",
        {"plan_id": "PLAN-00000023", "jobs": [job("M1", "ORD-X", 50, "2026-12-16T10:00")]},
    )
    check("an overlap without a replacement is still 400", response.status_code == 400, response.text)
    check("reset clears the command log", client.post("/reset").status_code == 200
          and client.get("/commands").get_json()["total"] == 0)

    # 23. Simulated weather events: a from-to range scales the solar forecast.
    import controller as controller_module
    from solar import SolarCurve

    def fake_curve(date_str, peak_kw=80.0, loss_factor=0.8, force_refresh=False):
        curve = SolarCurve(
            [{"time": f"{date_str}T{h:02d}:00", "solar_kw": 40.0 if 8 <= h < 16 else 0.0} for h in range(24)]
        )
        curve.source = "test"
        return curve

    real_curve = controller_module.get_solar_curve
    controller_module.get_solar_curve = fake_curve
    try:
        client.post("/reset", json={"clock": "2026-12-16T10:00"})
        check("no weather events at first", client.get("/weather/events").get_json()["events"] == [])
        for body, label in [
            ({"start": "2026-12-16T10:00", "end": "2026-12-16T09:00", "percent": 30}, "end before start"),
            ({"start": "2026-12-16T10:00", "end": "2026-12-17T10:00", "percent": -5}, "a negative percent"),
            ({"start": "2026-12-16T10:00", "end": "2026-12-17T10:00", "percent": 500}, "a percent over 300"),
            ({"end": "2026-12-17T10:00", "percent": 30}, "a missing start"),
            ({"start": "2026-12-16T10:00", "end": "2026-12-17T10:00"}, "a missing percent"),
        ]:
            response = client.post("/weather/events", json=body)
            check(f"a weather event with {label} is 400", response.status_code == 400, response.text)
        response = client.post(
            "/weather/events", json={"start": "2026-12-16T08:00", "end": "2026-12-18T00:00", "percent": 25}
        )
        check("a valid weather event is 201", response.status_code == 201, response.text)
        event = response.get_json()["event"]
        check("the event has an id and the range", event == {
            "id": "EV-1", "start": "2026-12-16T08:00", "end": "2026-12-18T00:00", "percent": 25.0,
        }, event)
        synced = client.post("/solar/sync").get_json()
        check("the PV meter follows the event", synced["solar_kw"] == 10.0
              and synced["forecast_solar_kw"] == 40.0 and synced["weather_event_percent"] == 25.0, synced)
        client.post("/weather/events", json={"start": "2026-12-16T10:00", "end": "2026-12-16T11:00", "percent": 300})
        synced = client.post("/solar/sync").get_json()
        check("the newest overlapping event wins, capped at the PV array", synced["solar_kw"] == 64.0, synced)
        response = client.delete("/weather/events/EV-2")
        check("one event can be removed", [e["id"] for e in response.get_json()["events"]] == ["EV-1"], response.text)
        check("removing an unknown event is 404", client.delete("/weather/events/EV-9").status_code == 404)
        client.post("/tick", json={"hours": 14})  # 2026-12-17T00:00, still inside EV-1 but night
        client.post("/reset", json={"clock": "2026-12-18T10:00"})
        check("reset clears the weather events", client.get("/weather/events").get_json()["events"] == [])
        client.post("/weather/events", json={"start": "2026-12-18T08:00", "end": "2026-12-18T12:00", "percent": 50})
        client.delete("/weather/events")
        check("clear all removes every event", client.get("/weather/events").get_json()["events"] == [])
        synced = client.post("/solar/sync").get_json()
        check("without an event the meter is the forecast", synced["solar_kw"] == 40.0
              and synced["weather_event_percent"] is None, synced)
    finally:
        controller_module.get_solar_curve = real_curve
        client.post("/reset", json={"clock": "now"})

    # 24. Operator changes are numbered so the bot can react to them.
    start = client.get("/changes").get_json()["revision"]
    client.post("/tick", json={"hours": 1})
    check("time passing is not a change", client.get(f"/changes?since={start}").get_json()["changes"] == [])
    client.post("/weather/events", json={"start": "2026-12-20T08:00", "end": "2026-12-21T08:00", "percent": 40})
    client.post("/solar/sync")
    client.post("/reset")
    changes = client.get(f"/changes?since={start}").get_json()
    check("weather and reset are logged in order; a meter sync is not a change",
          [c["kind"] for c in changes["changes"]] == ["weather", "reset"]
          and changes["revision"] == start + 2, changes)
    check("a change says what happened", "40% of forecast" in changes["changes"][0]["detail"], changes["changes"][0])
    check("since the latest revision there is nothing new",
          client.get(f"/changes?since={changes['revision']}").get_json()["changes"] == [])
    check("a bad since is 400", client.get("/changes?since=x").status_code == 400)

    print("\nAll controller tests passed.")


if __name__ == "__main__":
    main()
