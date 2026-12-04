"""Tests for the fake factory controller.

Run from the project root:

    python src/test_controller.py

The tests use Flask's test client, so you do not need to start the server
in another terminal first.
"""

from controller import app

client = app.test_client()


def check(label, condition, detail=""):
    if condition:
        print(f"PASS  {label}")
    else:
        raise AssertionError(f"FAIL  {label}  {detail}")


def main():
    client.post("/reset")

    # 0. The dashboard page is served by the controller.
    response = client.get("/dashboard")
    check(
        "dashboard page loads",
        response.status_code == 200 and b"SolarFlow" in response.data,
        response.status_code,
    )
    check(
        "dashboard has simulation controls",
        b"Simulation controls" in response.data and b"solarSlider" in response.data,
        response.status_code,
    )

    # 1. A start request without an approval must be refused.
    response = client.post(
        "/machines/M1/start",
        json={"order_id": "ORD-TEST", "units": 100},
    )
    check("start without approval is refused", response.status_code == 403, response.text)

    # 2. The manager approves.
    response = client.post("/approve/APR-TEST")
    check("manager approval is registered", response.status_code == 200, response.text)

    approvals = client.get("/approvals").get_json()["approvals"]
    check(
        "approvals endpoint shows the approval",
        any(item["approval_id"] == "APR-TEST" for item in approvals),
        approvals,
    )

    # 3. Now the start request works.
    response = client.post(
        "/machines/M1/start",
        json={
            "approval_id": "APR-TEST",
            "order_id": "ORD-TEST",
            "units": 100,
        },
    )
    check("start with approval works", response.status_code == 200, response.text)

    # 4. A busy machine cannot start a second job.
    response = client.post(
        "/machines/M1/start",
        json={
            "approval_id": "APR-TEST",
            "order_id": "ORD-TEST-2",
            "units": 50,
        },
    )
    check("busy machine is refused", response.status_code == 409, response.text)

    # 5. An unknown machine gives 404.
    response = client.post(
        "/machines/M9/start",
        json={
            "approval_id": "APR-TEST",
            "order_id": "ORD-TEST",
            "units": 50,
        },
    )
    check("unknown machine gives 404", response.status_code == 404, response.text)

    # 6. Meter maths: M1 draws 10 kW, solar is 6 kW, so grid is 4 kW.
    client.post("/solar", json={"kw": 6})
    reading = client.get("/meter").get_json()
    check(
        "meter shows 10 / 6 / 4",
        reading == {"load_kw": 10.0, "solar_kw": 6.0, "grid_kw": 4.0},
        reading,
    )

    # 7. M1 makes 50 units per hour, so 100 units take two hours.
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

    # 8. A job can be scheduled for a future hour.
    client.post("/reset")
    client.post("/approve/APR-FUTURE")
    response = client.post(
        "/machines/M2/start",
        json={
            "approval_id": "APR-FUTURE",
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

    print("\nAll controller tests passed.")


if __name__ == "__main__":
    main()
