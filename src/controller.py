"""Fake factory controller for SolarFlow AI.

This is a small web server that pretends to be a factory. It keeps the
machine states and the simulated clock in memory, so restarting the server
resets everything.

Run it from the project root:

    flask --app src/controller run

The agent talks to this server over HTTP. It is deliberately a separate
program: that makes every call a real network call instead of a Python
function returning a fixed answer.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

from flask import Flask, jsonify, request

SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from solar import get_solar_curve

BASE_DIR = Path(__file__).resolve().parent.parent
FACTORY_FILE = BASE_DIR / "data" / "factory.json"

app = Flask(__name__)

with FACTORY_FILE.open(encoding="utf-8") as handle:
    FACTORY = json.load(handle)

# Each machine keeps its own state. "status" is one of:
#   idle      -> not doing anything
#   scheduled -> a job is waiting for its start time
#   running   -> producing right now
#   done      -> finished the last job
MACHINES = {
    machine["id"]: {
        "id": machine["id"],
        "power_kw": machine["power_kw"],
        "units_per_hour": machine["units_per_hour"],
        "status": "idle",
        "job": None,
        "remaining": 0,
        "start_at": None,
    }
    for machine in FACTORY["machines"]
}

# The whole simulated world lives here. The demo starts at 08:00 on
# 5 December 2026. Use POST /reset to go back to this state.
START_CLOCK = datetime(2026, 12, 5, 8, 0)
STATE = {
    "clock": START_CLOCK,
    "solar_kw": 0.0,
    "approvals": {},
    "history": [],
}


def iso(moment: datetime) -> str:
    """Return a datetime as 2026-12-05T08:00 (no seconds, no timezone)."""
    return moment.strftime("%Y-%m-%dT%H:%M")


def machine_public(machine: dict) -> dict:
    """The part of a machine's state that the outside world may see."""
    return {
        "id": machine["id"],
        "power_kw": machine["power_kw"],
        "units_per_hour": machine["units_per_hour"],
        "status": machine["status"],
        "job": machine["job"],
        "remaining": machine["remaining"],
        "start_at": machine["start_at"],
    }


def meter() -> dict:
    """What the factory meter reports: load, solar, and grid in kW."""
    load_kw = sum(
        machine["power_kw"]
        for machine in MACHINES.values()
        if machine["status"] == "running"
    )
    solar_kw = float(STATE["solar_kw"])
    return {
        "load_kw": round(load_kw, 2),
        "solar_kw": round(solar_kw, 2),
        "grid_kw": round(max(0.0, load_kw - solar_kw), 2),
    }


@app.get("/")
def index():
    return jsonify(
        {
            "name": FACTORY["name"],
            "message": "Fake factory controller is running.",
            "routes": [
                "GET /config",
                "GET /machines",
                "GET /meter",
                "GET /clock",
                "GET /approvals",
                "GET /history",
                "GET /dashboard",
                "POST /clock",
                "POST /solar",
                "POST /solar/sync",
                "POST /approve/<approval_id>",
                "POST /machines/<id>/start",
                "POST /tick",
                "POST /reset",
            ],
        }
    )


@app.get("/config")
def get_config():
    """Fixed factory description used for planning."""
    return jsonify(FACTORY)


@app.get("/machines")
def get_machines():
    """Live state of every machine."""
    return jsonify({"machines": [machine_public(m) for m in MACHINES.values()]})


@app.get("/meter")
def get_meter():
    """Live load, solar, and grid values in kW."""
    return jsonify(meter())


@app.get("/clock")
def get_clock():
    """The current simulated time."""
    return jsonify({"clock": iso(STATE["clock"])})


@app.get("/approvals")
def get_approvals():
    """The approvals registered by the manager, newest last."""
    items = [
        {"approval_id": approval_id, "approved_at": info["approved_at"]}
        for approval_id, info in STATE["approvals"].items()
    ]
    return jsonify({"approvals": items[-10:]})


@app.get("/history")
def get_history():
    """The last jobs that finished."""
    return jsonify({"history": STATE["history"][-10:]})


@app.get("/dashboard")
def dashboard():
    """Read-only factory dashboard. It never changes the factory state."""
    return app.send_static_file("dashboard.html")


@app.post("/clock")
def set_clock():
    """Set the simulated clock. Used by the team before a demo, not by the agent."""
    data = request.get_json(silent=True) or {}
    value = data.get("clock")
    if not value:
        return jsonify({"error": "clock is required, for example 2026-12-05T08:00"}), 400
    try:
        STATE["clock"] = datetime.fromisoformat(value)
    except ValueError:
        return jsonify({"error": "clock must look like 2026-12-05T08:00"}), 400
    return jsonify({"clock": iso(STATE["clock"])})


@app.post("/solar")
def set_solar():
    """Set the simulated solar meter in kW."""
    data = request.get_json(silent=True) or {}
    try:
        solar_kw = float(data["kw"])
    except (KeyError, TypeError, ValueError):
        return jsonify({"error": "kw is required and must be a number"}), 400
    if solar_kw < 0:
        return jsonify({"error": "kw cannot be negative"}), 400
    STATE["solar_kw"] = solar_kw
    return jsonify(meter())


@app.post("/solar/sync")
def sync_solar():
    """Set the simulated PV meter from the forecast for the simulated hour.

    The dashboard calls this when it loads and after time jumps. The
    factory is still a simulation; this only makes the simulated PV meter
    follow the same forecast the agent uses.
    """
    clock = STATE["clock"]
    solar_config = FACTORY["solar"]
    try:
        curve = get_solar_curve(
            clock.strftime("%Y-%m-%d"),
            peak_kw=float(solar_config["peak_kw"]),
            loss_factor=float(solar_config["loss_factor"]),
        )
    except (KeyError, TypeError, ValueError) as error:
        return jsonify({"error": f"could not read solar settings: {error}"}), 500

    hour = clock.strftime("%Y-%m-%dT%H:00")
    match = next((item for item in curve if item["time"] == hour), None)
    if match is None:
        return jsonify({"error": f"no forecast entry for {hour}"}), 404

    STATE["solar_kw"] = match["solar_kw"]
    return jsonify(
        {
            "clock": iso(clock),
            "solar_kw": match["solar_kw"],
            "source": curve.source,
            "meter": meter(),
        }
    )


@app.post("/approve/<approval_id>")
def approve(approval_id):
    """Register a manager approval.

    This route is called by the Telegram bot when the manager presses
    Approve. The agent is never given a tool that calls it.
    """
    STATE["approvals"][approval_id] = {"approved_at": iso(STATE["clock"])}
    return jsonify({"approval_id": approval_id, "approved": True})


@app.post("/machines/<machine_id>/start")
def start_machine(machine_id):
    """Start a job on one machine.

    The request must include an approval_id that was registered through
    POST /approve. Without it the factory refuses with HTTP 403.
    """
    data = request.get_json(silent=True) or {}
    approval_id = data.get("approval_id")
    order_id = data.get("order_id")
    units = data.get("units")

    if not approval_id or approval_id not in STATE["approvals"]:
        return (
            jsonify(
                {"error": "approval_id is missing or was not approved by the manager"}
            ),
            403,
        )

    if machine_id not in MACHINES:
        return jsonify({"error": f"unknown machine {machine_id}"}), 404

    try:
        units = int(units)
    except (TypeError, ValueError):
        return jsonify({"error": "units must be a positive integer"}), 400
    if units <= 0:
        return jsonify({"error": "units must be a positive integer"}), 400
    if not order_id:
        return jsonify({"error": "order_id is required"}), 400

    machine = MACHINES[machine_id]
    if machine["status"] in ("running", "scheduled"):
        return jsonify({"error": f"{machine_id} is busy"}), 409

    start_at = data.get("start_at")
    if start_at:
        try:
            start_moment = datetime.fromisoformat(start_at)
        except ValueError:
            return jsonify({"error": "start_at must look like 2026-12-05T10:00"}), 400
    else:
        start_moment = STATE["clock"]

    machine.update(
        {
            "status": "scheduled" if start_moment > STATE["clock"] else "running",
            "job": order_id,
            "remaining": units,
            "start_at": iso(start_moment),
        }
    )
    return jsonify({"machine": machine_public(machine)})


@app.post("/tick")
def tick():
    """Advance simulated time by N hours and let machines produce."""
    data = request.get_json(silent=True) or {}
    try:
        hours = int(data.get("hours", 1))
    except (TypeError, ValueError):
        return jsonify({"error": "hours must be an integer"}), 400
    if hours < 0 or hours > 168:
        return jsonify({"error": "hours must be between 0 and 168"}), 400

    for _ in range(hours):
        # 1. Machines that are running produce for the hour that starts now.
        for machine in MACHINES.values():
            if machine["status"] != "running":
                continue
            produced = min(machine["units_per_hour"], machine["remaining"])
            machine["remaining"] -= produced
            if machine["remaining"] <= 0:
                machine["remaining"] = 0
                machine["status"] = "done"
                STATE["history"].append(
                    {
                        "order_id": machine["job"],
                        "machine_id": machine["id"],
                        # The hour that just ran ends one hour after the
                        # clock value we started this iteration with.
                        "finished_at": iso(STATE["clock"] + timedelta(hours=1)),
                    }
                )

        # 2. Advance the clock by one hour.
        STATE["clock"] += timedelta(hours=1)

        # 3. Activate jobs whose start time has arrived.
        for machine in MACHINES.values():
            if machine["status"] != "scheduled":
                continue
            if machine["start_at"] and datetime.fromisoformat(
                machine["start_at"]
            ) <= STATE["clock"]:
                machine["status"] = "running"

    return jsonify(
        {
            "clock": iso(STATE["clock"]),
            "machines": [machine_public(m) for m in MACHINES.values()],
            "meter": meter(),
            "history": STATE["history"][-10:],
        }
    )


@app.post("/reset")
def reset():
    """Put the factory back to its starting state. Used by tests and demos."""
    STATE["clock"] = START_CLOCK
    STATE["solar_kw"] = 0.0
    STATE["approvals"].clear()
    STATE["history"].clear()
    for machine in MACHINES.values():
        machine.update(
            {
                "status": "idle",
                "job": None,
                "remaining": 0,
                "start_at": None,
            }
        )
    return jsonify({"reset": True, "clock": iso(STATE["clock"])})


if __name__ == "__main__":
    app.run(port=5000, debug=True)
