"""Simulated factory controller for SolarFlow AI.

This is a small web server that pretends to be a factory. It keeps the
machine states and the simulated clock in memory, so restarting the server
resets everything, unless ``FACTORY_STATE_FILE`` names a file to keep them in.

Run it from the project root:

    flask --app src/controller run

The agent talks to this server over HTTP. It is deliberately a separate
program: that makes every call a real network call instead of a Python
function returning a fixed answer.

The controller is also the enforcement point for the human approval step.
A plan is only queued when the request carries a valid, unused approval
that was created by the manager through ``POST /approve``.

Optional settings for running it online (all off by default, see
``src/serve.py``):

- ``DASHBOARD_PASSWORD``: every change needs this password (HTTP Basic,
  any user name); looking at the dashboard stays open.
- ``REAL_CLOCK=1``: the factory clock moves one hour with every real hour.
- ``FACTORY_STATE_FILE``: the factory state survives a restart.
"""

from __future__ import annotations

import hmac
import json
import math
import os
import sys
import threading
from datetime import datetime, timedelta, time as dt_time
from pathlib import Path

from flask import Flask, g, jsonify, redirect, request, send_from_directory

try:
    # ``flask run`` loads .env itself when python-dotenv is installed.
    # Loading it here as well makes ``python src/controller.py`` behave the
    # same way. Existing environment variables always win.
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # pragma: no cover - dotenv is an optional convenience
    pass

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
#
# "queue" is the list of jobs waiting for this machine, ordered by start
# time. The first entry is the current or next job.
MACHINES = {
    machine["id"]: {
        "id": machine["id"],
        "power_kw": machine["power_kw"],
        "units_per_hour": machine["units_per_hour"],
        "status": "idle",
        "job": None,
        "job_name": None,
        "remaining": 0,
        "start_at": None,
        "queue": [],
    }
    for machine in FACTORY["machines"]
}

def current_hour() -> datetime:
    """The real local time, rounded down to the hour."""
    return datetime.now().replace(minute=0, second=0, microsecond=0)


# The whole simulated world lives here. The simulated clock starts at the
# real current hour, so "tomorrow" means the real tomorrow and the forecast
# is for real coming days. POST /reset with a clock moves the start; a reset
# without one goes back to the last start.
STATE = {
    "clock": current_hour(),
    "start_clock": current_hour(),
    "solar_kw": 0.0,
    "approvals": {},
    "history": [],
    # Every operating command the simulated controller receives or carries
    # out: QUEUE, START, FINISH, CANCEL. This is the "program that records
    # operating commands" of the proposal; no real machine is driven.
    "commands": [],
    # Simulated weather events from the dashboard: from-to ranges in which
    # the solar forecast is scaled to a percentage (cloudy days, clear
    # days). The agent reads them through GET /weather/events and uses them
    # like a forecast update; the PV meter follows them on /solar/sync.
    "weather_events": [],
    # Operator changes to the simulated world (weather, clock, reset), numbered so the bot can react to what changed since it last
    # looked: GET /changes?since=N. Time passing (/tick) is not a change.
    "revision": 0,
    "changes": [],
    # Machine stops (broken or in maintenance): from-to ranges in which a
    # machine produces nothing. ``end`` None means until it is repaired.
    "downtime": [],
    # REAL_CLOCK only: the last real hour the clock has already followed.
    "real_hour": current_hour(),
}

# One request at a time: a request may advance the clock and save the state.
STATE_LOCK = threading.Lock()


def real_clock_on() -> bool:
    return os.environ.get("REAL_CLOCK", "").strip() == "1"


def state_file() -> Path | None:
    value = os.environ.get("FACTORY_STATE_FILE", "").strip()
    return Path(value) if value else None


def _encode(value):
    if isinstance(value, datetime):
        return {"$datetime": value.isoformat()}
    raise TypeError(f"cannot save {type(value).__name__}")


def _decode(item: dict):
    return datetime.fromisoformat(item["$datetime"]) if "$datetime" in item else item


def save_state() -> None:
    """Write the factory state to FACTORY_STATE_FILE, if one is set.

    The new file replaces the old one in one step, so a crash while saving
    leaves the last good state.
    """
    path = state_file()
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump({"state": STATE, "machines": MACHINES}, handle, default=_encode, ensure_ascii=False)
    os.replace(temporary, path)


def load_state() -> bool:
    """Restore the state saved by ``save_state``. False when there is none.

    A damaged file stops the start with an error instead of silently
    dropping approved work.
    """
    path = state_file()
    if path is None or not path.exists():
        return False
    with path.open(encoding="utf-8") as handle:
        saved = json.load(handle, object_hook=_decode)
    STATE.update(saved["state"])
    for machine_id, machine in saved["machines"].items():
        if machine_id in MACHINES:
            # Power and speed always come from data/factory.json.
            fixed = {key: MACHINES[machine_id][key] for key in ("power_kw", "units_per_hour")}
            MACHINES[machine_id].update({**machine, **fixed})
    return True


load_state()

MAX_CHANGES = 100


def record_change(kind: str, detail: str, **extra) -> None:
    """Note an operator change to the simulated world.

    ``extra`` carries structured fields (for machines: machine_id, action,
    start, end, reason, source; for weather: action, start, end, percent) so
    the bot can word its own notice.
    """
    STATE["revision"] += 1
    STATE["changes"].append(
        {"revision": STATE["revision"], "at": iso(STATE["clock"]), "kind": kind, "detail": detail, **extra}
    )
    del STATE["changes"][:-MAX_CHANGES]

MAX_DOWNTIME = 50


def downtime_at(machine_id: str, moment: datetime) -> dict | None:
    """The stop that covers ``moment`` on this machine, if any."""
    hour = iso(moment)
    for item in STATE["downtime"]:
        if item["machine_id"] == machine_id and item["start"] <= hour and (
            item["end"] is None or hour < item["end"]
        ):
            return item
    return None


def downtime_overlaps(machine_id: str, start: datetime, end: datetime) -> dict | None:
    """The first stop on this machine that overlaps [start, end), if any."""
    first, last = iso(start), iso(end)
    for item in STATE["downtime"]:
        if item["machine_id"] == machine_id and item["start"] < last and (
            item["end"] is None or first < item["end"]
        ):
            return item
    return None


MAX_EVENT_PERCENT = 300.0
MAX_EVENTS = 20


def event_percent(hour: str) -> float | None:
    """The solar percentage of the newest weather event covering ``hour``."""
    percent = None
    for event in STATE["weather_events"]:
        if event["start"] <= hour < event["end"]:
            percent = event["percent"]
    return percent


def log_command(command: str, job: dict, **extra) -> None:
    """Append one operating command to the controller's command log."""
    entry = {
        "at": iso(STATE["clock"]),
        "command": command,
        "machine_id": job["machine_id"],
        "order_id": job["order_id"],
        "plan_id": job.get("plan_id"),
        "units": job["units"],
        "start_at": iso(job["start_at"]),
        "end_at": iso(job["end_at"]),
    }
    entry.update(extra)
    STATE["commands"].append(entry)


class RequestError(Exception):
    """A request problem that becomes a JSON error with an HTTP code."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


def iso(moment: datetime) -> str:
    """Return a datetime as 2026-12-05T08:00 (no seconds, no timezone)."""
    return moment.strftime("%Y-%m-%dT%H:%M")


def parse_hour(value, field: str) -> datetime:
    """Parse a plan datetime that must be exactly on the hour."""
    if not isinstance(value, str):
        raise RequestError(f"{field} must look like 2026-12-05T10:00")
    try:
        moment = datetime.strptime(value, "%Y-%m-%dT%H:%M")
    except ValueError:
        raise RequestError(f"{field} must look like 2026-12-05T10:00")
    if moment.minute != 0 or moment.second != 0:
        raise RequestError(f"{field} must start on the hour")
    return moment


def parse_clock(value) -> datetime:
    """Parse a clock value for POST /clock and POST /reset.

    Only naive local times are accepted; a timezone-aware value would later
    fail every comparison with the naive plan times.
    """
    if not isinstance(value, str):
        raise RequestError("clock must look like 2026-12-05T08:00")
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        raise RequestError("clock must look like 2026-12-05T08:00")
    if moment.tzinfo is not None:
        raise RequestError("clock must be local time without a timezone")
    return moment


def key_matches(supplied) -> bool:
    """Compare the manager key in constant time."""
    if not isinstance(supplied, str):
        return False
    return hmac.compare_digest(supplied.encode("utf-8"), manager_key().encode("utf-8"))


def positive_int(value, field: str) -> int:
    """Accept a real positive integer only (no floats, strings, or bools)."""
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise RequestError(f"{field} must be a positive integer")
    return value


def manager_key() -> str:
    """The shared secret between the bot and this controller."""
    return os.environ.get("MANAGER_KEY", "").strip()


def job_public(job: dict) -> dict:
    """The part of a queued job that the outside world may see."""
    return {
        "order_id": job["order_id"],
        "order_name": job.get("order_name") or job["order_id"],
        "machine_id": job["machine_id"],
        "units": job["units"],
        "remaining": job["remaining"],
        "start_at": iso(job["start_at"]),
        "end_at": iso(job["end_at"]),
        "plan_id": job.get("plan_id"),
        "started": is_started(job),
    }


def delays(machine: dict) -> list[dict]:
    """What a stop on this machine changed for each queued job, in queue order.

    A job that lost hours ends later than planned and pushes the jobs behind
    it, exactly as ``advance`` will run them. An entry is empty for a job that
    is still on its planned time; otherwise it has ``expected_end_at``,
    ``expected_start_at`` when it also begins later, and ``waits_for_repair`` when a stop has no known end (the time then assumes
    that the machine works again at once).
    """
    step = timedelta(hours=1)
    free = STATE["clock"].replace(minute=0, second=0, microsecond=0)
    result = []
    for job in machine["queue"]:
        moment = max(free, job["start_at"])
        remaining, waits, begins = job["remaining"], False, None
        while remaining > 0:
            stop = downtime_at(machine["id"], moment)
            if stop is not None and stop["end"] is not None:
                moment = datetime.fromisoformat(stop["end"])
                continue
            waits = waits or stop is not None
            begins = begins or moment
            remaining -= machine["units_per_hour"]
            moment += step
        free = moment
        entry = {"expected_end_at": iso(moment)} if moment > job["end_at"] else {}
        if begins and not is_started(job) and begins > job["start_at"]:
            entry["expected_start_at"] = iso(begins)
        if waits:
            entry["waits_for_repair"] = True
        result.append(entry)
    return result


def machine_public(machine: dict) -> dict:
    """The part of a machine's state that the outside world may see."""
    stop = downtime_at(machine["id"], STATE["clock"])
    queue = machine["queue"]
    return {
        "id": machine["id"],
        "power_kw": machine["power_kw"],
        "units_per_hour": machine["units_per_hour"],
        "status": machine["status"],
        "job": machine["job"],
        "job_name": queue[0].get("order_name", queue[0]["order_id"]) if queue else machine.get("job_name"),
        "remaining": machine["remaining"],
        "start_at": machine["start_at"],
        "down": stop is not None,
        "down_until": stop["end"] if stop else None,
        "down_reason": stop["reason"] if stop else None,
    }


def meter() -> dict:
    """What the factory meter reports: load, solar, and grid in kW."""
    load_kw = sum(
        machine["power_kw"]
        for machine in MACHINES.values()
        if machine["status"] == "running"
    )  # A stopped machine has status "down" and draws nothing.
    solar_kw = float(STATE["solar_kw"])
    return {
        "load_kw": round(load_kw, 2),
        "solar_kw": round(solar_kw, 2),
        "grid_kw": round(max(0.0, load_kw - solar_kw), 2),
    }


def refresh_machine_view(machine: dict) -> None:
    """Keep the dashboard fields in sync with the machine's queue."""
    queue = machine["queue"]
    down = downtime_at(machine["id"], STATE["clock"]) is not None
    if queue:
        job = queue[0]
        machine["job"] = job["order_id"]
        machine["job_name"] = job.get("order_name", job["order_id"])
        machine["remaining"] = job["remaining"]
        machine["start_at"] = iso(job["start_at"])
        if down:
            machine["status"] = "down"
        elif job["start_at"] <= STATE["clock"]:
            machine["status"] = "running"
        else:
            machine["status"] = "scheduled"
        return
    if down:
        machine["status"] = "down"
        machine["job"] = None
        machine["remaining"] = 0
        machine["start_at"] = None
        return
    if machine["status"] == "down":
        machine["status"] = "idle"

    # No queued job. Keep "done" so the dashboard can show the last finish;
    # otherwise the machine is simply idle.
    if machine["status"] != "done":
        machine["status"] = "idle"
        machine["job"] = None
        machine["remaining"] = 0
        machine["start_at"] = None


def prepare_job(job, now: datetime) -> dict:
    """Validate one plan job and return an internal queue entry.

    This never changes any state. Callers validate every job first and only
    then apply the whole plan, so ``POST /schedule`` is all-or-nothing.
    """
    if not isinstance(job, dict):
        raise RequestError("each job must be an object")

    machine_id = job.get("machine_id")
    if not isinstance(machine_id, str) or machine_id not in MACHINES:
        raise RequestError(f"unknown machine {machine_id}", 404)

    order_id = job.get("order_id")
    if not isinstance(order_id, str) or not order_id.strip():
        raise RequestError("order_id is required")

    units = positive_int(job.get("units"), "units")
    start = parse_hour(job.get("start_at"), "start_at")
    if start < now:
        raise RequestError(f"job for {order_id} starts in the past")

    units_per_hour = MACHINES[machine_id]["units_per_hour"]
    duration = math.ceil(units / units_per_hour)
    end = start + timedelta(hours=duration)

    # The extended shift is the widest window the factory allows. A plan
    # only uses it when the manager approves the "extended shift" option.
    work = FACTORY.get("extended_hours") or FACTORY["work_hours"]
    work_start = int(work["start"])
    work_end = int(work["end"])
    if start.date() != end.date():
        raise RequestError(f"job for {order_id} crosses a workday")
    work_start_at = datetime.combine(start.date(), dt_time(work_start))
    work_end_at = datetime.combine(start.date(), dt_time(work_end))
    if start < work_start_at or end > work_end_at:
        raise RequestError(
            f"job for {order_id} is outside work hours "
            f"{work_start:02d}:00-{work_end:02d}:00"
        )

    end_at = job.get("end_at")
    if end_at is not None and parse_hour(end_at, "end_at") != end:
        raise RequestError(
            f"job for {order_id} end_at does not match its units"
        )
    stop = downtime_overlaps(machine_id, start, end)
    if stop is not None:
        raise RequestError(f"job for {order_id} runs while {machine_id} is stopped ({stop['id']})")

    name = job.get("order_name")
    return {
        "order_name": name.strip() if isinstance(name, str) and name.strip() else order_id,
        "order_id": order_id,
        "machine_id": machine_id,
        "units": units,
        "remaining": units,
        "start_at": start,
        "end_at": end,
    }


def is_started(job: dict) -> bool:
    """True once a job has produced anything, or reached its start time on a
    machine that is working. A job waiting on a stopped machine that has not
    produced anything yet can still be moved to another machine."""
    if job["remaining"] < job["units"]:
        return True
    if job["start_at"] > STATE["clock"]:
        return False
    return downtime_at(job["machine_id"], STATE["clock"]) is None


def check_overlaps(prepared: list[dict], replaced_plan: str | None = None) -> None:
    """Reject overlapping jobs on the same machine.

    Checks the plan against itself and against jobs already queued or
    running. Jobs of ``replaced_plan`` that have not started are ignored,
    because an approved replacement removes them. This only reads state.
    """
    by_machine: dict[str, list[dict]] = {}
    for job in prepared:
        by_machine.setdefault(job["machine_id"], []).append(job)

    for machine_id, jobs in by_machine.items():
        jobs.sort(key=lambda item: item["start_at"])
        for first, second in zip(jobs, jobs[1:]):
            if second["start_at"] < first["end_at"]:
                raise RequestError(f"jobs overlap on {machine_id}")

        for existing in MACHINES[machine_id]["queue"]:
            if (
                replaced_plan is not None
                and existing.get("plan_id") == replaced_plan
                and not is_started(existing)
            ):
                continue
            for job in jobs:
                if (
                    job["start_at"] < existing["end_at"]
                    and existing["start_at"] < job["end_at"]
                ):
                    raise RequestError(
                        f"job for {job['order_id']} overlaps a queued job "
                        f"on {machine_id}"
                    )


# These POST routes are open without the dashboard password: approving and
# scheduling have their own check (MANAGER_KEY and the approval), and a meter
# sync only reads the forecast (the dashboard calls it when it loads).
OPEN_ENDPOINTS = {"approve", "schedule", "start_machine", "sync_solar"}


def password_ok() -> bool:
    """True when the request carries the dashboard password, or none is set."""
    password = os.environ.get("DASHBOARD_PASSWORD", "").strip()
    if not password:
        return True
    supplied = request.authorization.password if request.authorization else None
    return hmac.compare_digest((supplied or "").encode("utf-8"), password.encode("utf-8"))


@app.before_request
def guard_and_follow_clock():
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        # The browser remembers the password, so another site must not be
        # able to send a change on the operator's behalf.
        if request.headers.get("Sec-Fetch-Site") == "cross-site":
            return jsonify({"error": "changes from another site are not allowed"}), 403
        if request.endpoint not in OPEN_ENDPOINTS and not password_ok():
            response = jsonify({"error": "the dashboard password is required"})
            # Browsers show their own password box for this header.
            response.headers["WWW-Authenticate"] = 'Basic realm="SolarFlow", charset="UTF-8"'
            return response, 401
    STATE_LOCK.acquire()
    g.has_lock = True
    follow_real_clock()
    return None


@app.after_request
def save_after_change(response):
    if g.get("has_lock") and request.method not in ("GET", "HEAD", "OPTIONS"):
        save_state()
    return response


@app.teardown_request
def release_lock(_error=None):
    if g.pop("has_lock", False):
        STATE_LOCK.release()


def follow_real_clock() -> None:
    """With REAL_CLOCK=1, advance the factory by the real hours that passed.

    Checked on every request (the bot asks every few seconds), so hours that
    passed while the server was off are caught up too. Jumping ahead on the
    dashboard still works; the clock then goes on from there.
    """
    if not real_clock_on():
        return
    now = current_hour()
    hours = int((now - STATE["real_hour"]).total_seconds() // 3600)
    if hours <= 0:
        return
    STATE["real_hour"] = now
    advance(hours)
    try:
        update_solar_meter()
    except RequestError as error:
        print(f"[clock] solar meter not updated: {error.message}")
    save_state()


@app.errorhandler(RequestError)
def handle_request_error(error: RequestError):
    return jsonify({"error": error.message}), error.status


@app.get("/")
def index():
    return jsonify(
        {
            "name": FACTORY["name"],
            "message": "Simulated factory controller is running.",
            "routes": [
                "GET /config",
                "GET /machines",
                "GET /commands",
                "GET /meter",
                "GET /clock",
                "GET /approvals",
                "GET /history",
                "GET /schedule",
                "GET /dashboard",
                "POST /clock",
                "POST /solar/sync",
                "GET /weather/events",
                "POST /weather/events",
                "DELETE /weather/events[/<id>]",
                "GET /changes?since=N",
                "POST /approve/<approval_id>",
                "POST /schedule",
                "POST /machines/<id>/start",
                "GET /downtime",
                "POST /machines/<id>/stop",
                "POST /machines/<id>/repair",
                "DELETE /downtime/<id>",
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
    """The current simulated time and the time a reset returns to."""
    return jsonify({"clock": iso(STATE["clock"]), "start": iso(STATE["start_clock"])})


@app.get("/approvals")
def get_approvals():
    """The approvals registered by the manager, newest last.

    ``?plan_id=PLAN-…`` returns every approval for that plan (none after a
    reset), so the bot can tell whether the controller still knows a plan.
    """
    wanted = request.args.get("plan_id")
    items = [
        {
            "approval_id": approval_id,
            "plan_id": info["plan_id"],
            "approved_at": info["approved_at"],
            "used": bool(info["used"]),
        }
        for approval_id, info in STATE["approvals"].items()
        if wanted is None or info["plan_id"] == wanted
    ]
    return jsonify({"approvals": items if wanted is not None else items[-10:]})


@app.get("/history")
def get_history():
    """The last jobs that finished."""
    return jsonify({"history": STATE["history"][-10:]})


@app.get("/commands")
def get_commands():
    """The operating-command log of the simulated controller, newest last.

    ``?limit=N`` returns the last N entries (default 50, at most 500).
    """
    try:
        limit = int(request.args.get("limit", 50))
    except ValueError:
        return jsonify({"error": "limit must be an integer"}), 400
    limit = max(1, min(limit, 500))
    return jsonify({"commands": STATE["commands"][-limit:], "total": len(STATE["commands"])})


@app.get("/schedule")
def get_schedule():
    """Each machine's current job and queue."""
    machines = []
    for machine in MACHINES.values():
        queue = [{**job_public(job), **late} for job, late in zip(machine["queue"], delays(machine))]
        current = None
        if machine["queue"] and machine["queue"][0]["start_at"] <= STATE["clock"]:
            current = dict(queue[0])
        machines.append(
            {
                "id": machine["id"],
                "status": machine["status"],
                "current": current,
                "queue": queue,
            }
        )
    return jsonify({"clock": iso(STATE["clock"]), "machines": machines})


@app.get("/dashboard")
def dashboard():
    """The factory dashboard: the 3D page, on live data."""
    return redirect("/factory/")


@app.get("/dashboard/classic")
def classic_dashboard():
    """The earlier, simpler dashboard. It works on devices without 3D."""
    return app.send_static_file("dashboard.html")


@app.get("/factory/")
@app.get("/factory/<path:name>")
def factory_page(name: str = "index.html"):
    """The daily 3D page, with live data instead of samples.

    static/factory3d is the version for the video; it is not served here.
    """
    folder = "factory3d-live" if name == "data.js" else "factory3d-daily"
    # Some Windows machines report .js as plain text, which browsers refuse
    # to run as a module.
    mimetype = "text/javascript" if name.endswith(".js") else None
    return send_from_directory(Path(app.static_folder) / folder, name, mimetype=mimetype)


@app.post("/clock")
def set_clock():
    """Set the simulated clock. Used by the team before a demo, not by the agent."""
    data = request.get_json(silent=True) or {}
    value = data.get("clock")
    if not value:
        return jsonify({"error": "clock is required, for example 2026-12-05T08:00"}), 400
    STATE["clock"] = parse_clock(value)
    record_change("clock", f"clock set to {iso(STATE['clock'])}")
    return jsonify({"clock": iso(STATE["clock"])})


@app.post("/solar/sync")
def sync_solar():
    """Set the simulated PV meter from the forecast for the simulated hour.

    The dashboard calls this when it loads, after time jumps, and after
    weather changes. This is the only way the meter changes: it always
    follows the real forecast plus any weather event. There is no manual
    override.
    """
    return jsonify(update_solar_meter())


def update_solar_meter() -> dict:
    """Read the forecast for the clock's hour into the PV meter."""
    clock = STATE["clock"]
    solar_config = FACTORY["solar"]
    try:
        curve = get_solar_curve(
            clock.strftime("%Y-%m-%d"),
            peak_kw=float(solar_config["peak_kw"]),
            loss_factor=float(solar_config["loss_factor"]),
        )
    except (KeyError, TypeError, ValueError) as error:
        raise RequestError(f"could not read solar settings: {error}", 500)

    hour = clock.strftime("%Y-%m-%dT%H:00")
    match = next((item for item in curve if item["time"] == hour), None)
    if match is None:
        raise RequestError(f"no forecast entry for {hour}", 404)

    solar_kw = float(match["solar_kw"])
    percent = event_percent(hour)
    if percent is not None:
        max_kw = float(solar_config["peak_kw"]) * float(solar_config["loss_factor"])
        solar_kw = round(min(solar_kw * percent / 100.0, max_kw), 3)
    STATE["solar_kw"] = solar_kw
    return {
        "clock": iso(clock),
        "solar_kw": solar_kw,
        "forecast_solar_kw": match["solar_kw"],
        "weather_event_percent": percent,
        "source": curve.source,
        "meter": meter(),
    }


@app.get("/changes")
def get_changes():
    """Operator changes after revision ``?since=N`` (default: all kept)."""
    try:
        since = int(request.args.get("since", 0))
    except ValueError:
        return jsonify({"error": "since must be an integer"}), 400
    return jsonify({
        "revision": STATE["revision"],
        "changes": [c for c in STATE["changes"] if c["revision"] > since],
    })


@app.get("/weather/events")
def get_weather_events():
    """The simulated weather events, oldest first."""
    return jsonify({"events": STATE["weather_events"]})


@app.post("/weather/events")
def add_weather_event():
    """Add a simulated weather event: solar at ``percent`` of the forecast.

    Body: ``{"start": "2026-12-15T08:00", "end": "2026-12-17T18:00",
    "percent": 30}``. Hours from start up to (not including) end are
    affected; a newer event wins where two overlap. Demo operator only.
    """
    data = request.get_json(silent=True) or {}
    if not isinstance(data.get("start"), str) or not isinstance(data.get("end"), str):
        raise RequestError("start and end are required, for example 2026-12-15T08:00")
    start = parse_clock(data.get("start")).replace(minute=0, second=0, microsecond=0)
    end = parse_clock(data.get("end")).replace(minute=0, second=0, microsecond=0)
    if end <= start:
        raise RequestError("end must be after start")
    try:
        percent = float(data["percent"])
    except (KeyError, TypeError, ValueError):
        raise RequestError("percent is required and must be a number")
    if not 0 <= percent <= MAX_EVENT_PERCENT:
        raise RequestError(f"percent must be between 0 and {MAX_EVENT_PERCENT:g}")
    if len(STATE["weather_events"]) >= MAX_EVENTS:
        raise RequestError(f"at most {MAX_EVENTS} events; clear some first")
    number = max((int(e["id"].split("-")[1]) for e in STATE["weather_events"]), default=0) + 1
    event = {"id": f"EV-{number}", "start": iso(start), "end": iso(end), "percent": round(percent, 1)}
    STATE["weather_events"].append(event)
    record_change(
        "weather",
        f"weather event {event['id']} added: solar {event['percent']:g}% of forecast, "
        f"{event['start']} to {event['end']}",
        action="add", start=event["start"], end=event["end"], percent=event["percent"],
    )
    return jsonify({"event": event, "events": STATE["weather_events"]}), 201


@app.delete("/weather/events")
def clear_weather_events():
    """Remove every simulated weather event."""
    if STATE["weather_events"]:
        record_change(
            "weather", "all weather events removed", action="remove",
            start=min(e["start"] for e in STATE["weather_events"]),
            end=max(e["end"] for e in STATE["weather_events"]),
        )
    STATE["weather_events"].clear()
    return jsonify({"events": []})


@app.delete("/weather/events/<event_id>")
def delete_weather_event(event_id):
    """Remove one simulated weather event."""
    removed = next((e for e in STATE["weather_events"] if e["id"] == event_id), None)
    if removed is None:
        raise RequestError(f"unknown event {event_id}", 404)
    STATE["weather_events"].remove(removed)
    record_change("weather", f"weather event {event_id} removed", action="remove",
                  start=removed["start"], end=removed["end"])
    return jsonify({"events": STATE["weather_events"]})


@app.get("/downtime")
def get_downtime():
    """Machine stops (broken or in maintenance), oldest first."""
    return jsonify({"downtime": STATE["downtime"], "clock": iso(STATE["clock"])})


@app.post("/machines/<machine_id>/stop")
def stop_machine(machine_id):
    """Record that a machine is stopped (broken or in maintenance).

    Body (all optional): ``{"start": "2026-12-15T08:00", "end":
    "2026-12-16T08:00", "reason": "motor fault"}``. ``start`` defaults to
    now; no ``end`` means until it is repaired. ``"extend": true`` gives the
    stop that is already running a new ``end`` instead of adding a second one. A stopped machine produces
    nothing; its waiting jobs pause until it works again or are moved by an
    approved replacement plan.
    """
    if machine_id not in MACHINES:
        raise RequestError(f"unknown machine {machine_id}", 404)
    data = request.get_json(silent=True) or {}
    start = (
        parse_clock(data["start"]).replace(minute=0, second=0, microsecond=0)
        if data.get("start") else STATE["clock"]
    )
    end = None
    if data.get("end"):
        end = parse_clock(data["end"]).replace(minute=0, second=0, microsecond=0)
        if end <= start:
            raise RequestError("end must be after start")
    if end is not None and end <= STATE["clock"]:
        raise RequestError("that stop is already over")
    reason = data.get("reason")
    reason = reason.strip()[:120] if isinstance(reason, str) and reason.strip() else None
    source = "chat" if data.get("source") == "chat" else "dashboard"
    running = downtime_at(machine_id, STATE["clock"])
    if data.get("extend") is True and running is not None and end is not None:
        for other in STATE["downtime"]:
            if (other is not running and other["machine_id"] == machine_id
                    and running["start"] < other["start"] < iso(end)):
                raise RequestError(f"{machine_id} already has a stop in that time")
        running["end"] = iso(end)
        running["reason"] = reason or running["reason"]
        record_change(
            "machine", f"{machine_id} stopped from {running['start']} to {running['end']}",
            machine_id=machine_id, action="stop", start=running["start"], end=running["end"],
            reason=running["reason"], source=source,
        )
        for machine in MACHINES.values():
            refresh_machine_view(machine)
        return jsonify({"stop": running, "downtime": STATE["downtime"], "extended": True})
    if len(STATE["downtime"]) >= MAX_DOWNTIME:
        raise RequestError(f"at most {MAX_DOWNTIME} stops; remove some first")
    if downtime_overlaps(machine_id, start, end or start + timedelta(days=3650)):
        raise RequestError(f"{machine_id} already has a stop in that time")
    number = max((int(d["id"].split("-")[1]) for d in STATE["downtime"]), default=0) + 1
    item = {
        "id": f"DT-{number}",
        "machine_id": machine_id,
        "start": iso(start),
        "end": iso(end) if end else None,
        "reason": reason,
    }
    STATE["downtime"].append(item)
    record_change(
        "machine",
        f"{machine_id} stopped from {item['start']} "
        + (f"to {item['end']}" if item["end"] else "until repaired")
        + (f" ({reason})" if reason else ""),
        machine_id=machine_id, action="stop", start=item["start"], end=item["end"],
        reason=reason, source=source,
    )
    for machine in MACHINES.values():
        refresh_machine_view(machine)
    return jsonify({"stop": item, "downtime": STATE["downtime"]}), 201


@app.post("/machines/<machine_id>/repair")
def repair_machine(machine_id):
    """The machine works again now: its current stop ends at this hour."""
    if machine_id not in MACHINES:
        raise RequestError(f"unknown machine {machine_id}", 404)
    data = request.get_json(silent=True) or {}
    stop = downtime_at(machine_id, STATE["clock"])
    if stop is None and data.get("upcoming") is True:
        # Call off the next stop that has not begun.
        stop = min((d for d in STATE["downtime"]
                    if d["machine_id"] == machine_id and d["start"] > iso(STATE["clock"])),
                   key=lambda d: d["start"], default=None)
    if stop is None:
        raise RequestError(f"{machine_id} is not stopped now", 409)
    source = "chat" if data.get("source") == "chat" else "dashboard"
    if stop["start"] >= iso(STATE["clock"]):
        STATE["downtime"].remove(stop)
    else:
        stop["end"] = iso(STATE["clock"])
    record_change(
        "machine", f"{machine_id} works again from {iso(STATE['clock'])}",
        machine_id=machine_id, action="repair", start=iso(STATE["clock"]), end=None,
        reason=None, source=source,
    )
    for machine in MACHINES.values():
        refresh_machine_view(machine)
    return jsonify({"repaired": machine_id, "downtime": STATE["downtime"]})


@app.delete("/downtime/<stop_id>")
def delete_downtime(stop_id):
    """Remove one recorded stop (for example a maintenance that was called off)."""
    before = len(STATE["downtime"])
    STATE["downtime"][:] = [d for d in STATE["downtime"] if d["id"] != stop_id]
    if len(STATE["downtime"]) == before:
        raise RequestError(f"unknown stop {stop_id}", 404)
    record_change("machine", f"stop {stop_id} removed")
    for machine in MACHINES.values():
        refresh_machine_view(machine)
    return jsonify({"downtime": STATE["downtime"]})


@app.post("/approve/<approval_id>")
def approve(approval_id):
    """Register a manager approval for one plan.

    This route is called by the Telegram bot when the manager presses
    Approve. The agent is never given a tool that calls it. The controller
    refuses the request when it has no MANAGER_KEY, because it could not
    enforce the approval boundary.
    """
    key = manager_key()
    if not key:
        return (
            jsonify({"error": "controller is missing MANAGER_KEY; approval is disabled"}),
            503,
        )

    if not key_matches(request.headers.get("X-Manager-Key")):
        return jsonify({"error": "missing or wrong X-Manager-Key"}), 403

    data = request.get_json(silent=True) or {}
    plan_id = data.get("plan_id")
    if not isinstance(plan_id, str) or not plan_id.strip():
        return jsonify({"error": "plan_id is required"}), 400

    if approval_id in STATE["approvals"]:
        return jsonify({"error": f"approval {approval_id} already exists"}), 409

    STATE["approvals"][approval_id] = {
        "plan_id": plan_id,
        "approved_at": iso(STATE["clock"]),
        "used": False,
    }
    return jsonify({"approval_id": approval_id, "plan_id": plan_id, "approved": True})


@app.post("/schedule")
def schedule():
    """Validate a whole plan and queue its jobs.

    The request must name an unused approval whose plan_id matches the
    plan. Every job is validated before anything changes, so a bad plan
    leaves the factory untouched and the approval unused.
    """
    if not manager_key():
        return (
            jsonify({"error": "controller is missing MANAGER_KEY; scheduling is disabled"}),
            503,
        )

    data = request.get_json(silent=True) or {}
    approval_id = data.get("approval_id")
    approval = (
        STATE["approvals"].get(approval_id)
        if isinstance(approval_id, str)
        else None
    )
    if approval is None:
        return jsonify({"error": "approval_id is missing or was not approved"}), 403
    if approval["used"]:
        return jsonify({"error": f"approval {approval_id} was already used"}), 409

    plan = data.get("plan")
    if not isinstance(plan, dict):
        return jsonify({"error": "plan must be an object"}), 400

    plan_id = plan.get("plan_id")
    if not isinstance(plan_id, str) or not plan_id.strip():
        return jsonify({"error": "plan.plan_id is required"}), 400
    if plan_id != approval["plan_id"]:
        return jsonify({"error": "plan_id does not match the approval"}), 400

    jobs = plan.get("jobs")
    if not isinstance(jobs, list):
        return jsonify({"error": "plan.jobs must be a list"}), 400
    replaces = plan.get("replaces_plan_id")
    if not jobs and replaces is None:
        # An empty plan would use up the approval without doing anything.
        # An empty replacement is allowed: it only withdraws unstarted jobs.
        return jsonify({"error": "plan.jobs must contain at least one job"}), 400

    if replaces is not None and (not isinstance(replaces, str) or not replaces.strip()):
        return jsonify({"error": "plan.replaces_plan_id must be a plan ID"}), 400

    # Validate everything before changing anything.
    prepared = [prepare_job(job, STATE["clock"]) for job in jobs]
    for job in prepared:
        job["plan_id"] = plan_id
    check_overlaps(prepared, replaces)

    # All-or-nothing: from here on the plan is known to be valid.
    approval["used"] = True
    withdrawn = []
    if replaces is not None:
        # The manager approved a replacement: jobs of the old plan that have
        # not started are withdrawn. Started jobs always run to the end.
        for machine in MACHINES.values():
            keep = []
            for job in machine["queue"]:
                if job.get("plan_id") == replaces and not is_started(job):
                    log_command("CANCEL", job, reason=f"replaced by {plan_id}")
                    withdrawn.append({
                        "order_id": job["order_id"], "machine_id": job["machine_id"],
                        "units": job["units"], "start_at": iso(job["start_at"]),
                    })
                else:
                    keep.append(job)
            machine["queue"] = keep
    for job in prepared:
        MACHINES[job["machine_id"]]["queue"].append(job)
        log_command("QUEUE", job, approval_id=approval_id)
    for machine in MACHINES.values():
        machine["queue"].sort(key=lambda item: item["start_at"])
        refresh_machine_view(machine)

    return jsonify(
        {
            "scheduled": True,
            "plan_id": plan_id,
            "approval_id": approval_id,
            "clock": iso(STATE["clock"]),
            "cancelled_jobs": len(withdrawn),
            "withdrawn": withdrawn,
            "machines": [machine_public(m) for m in MACHINES.values()],
        }
    )


@app.post("/machines/<machine_id>/start")
def start_machine(machine_id):
    """Start one job on one machine through a manager approval.

    This is a legacy manual path. It uses the same approval rules as
    ``POST /schedule``: the approval must exist, be unused, and be tied to
    the same plan_id.
    """
    data = request.get_json(silent=True) or {}
    approval_id = data.get("approval_id")
    approval = (
        STATE["approvals"].get(approval_id)
        if isinstance(approval_id, str)
        else None
    )
    if approval is None:
        return (
            jsonify(
                {"error": "approval_id is missing or was not approved by the manager"}
            ),
            403,
        )
    if approval["used"]:
        return jsonify({"error": f"approval {approval_id} was already used"}), 409

    plan_id = data.get("plan_id")
    if not isinstance(plan_id, str) or not plan_id.strip():
        return jsonify({"error": "plan_id is required"}), 400
    if plan_id != approval["plan_id"]:
        return jsonify({"error": "plan_id does not match the approval"}), 400

    job_data = {
        "machine_id": machine_id,
        "order_id": data.get("order_id"),
        "units": data.get("units"),
        "start_at": data.get("start_at") or iso(STATE["clock"]),
    }
    if data.get("end_at") is not None:
        job_data["end_at"] = data.get("end_at")
    job = prepare_job(job_data, STATE["clock"])

    machine = MACHINES[machine_id]
    if machine["queue"]:
        return jsonify({"error": f"{machine_id} is busy"}), 409

    approval["used"] = True
    job["plan_id"] = plan_id
    machine["queue"].append(job)
    log_command("QUEUE", job, approval_id=approval_id)
    refresh_machine_view(machine)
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

    advance(hours)
    return jsonify(
        {
            "clock": iso(STATE["clock"]),
            "machines": [machine_public(m) for m in MACHINES.values()],
            "meter": meter(),
            "history": STATE["history"][-10:],
        }
    )


def advance(hours: int) -> None:
    """Move the clock forward hour by hour and let machines produce."""
    for _ in range(hours):
        # 1. Machines that are running produce for the hour that starts now.
        for machine in MACHINES.values():
            if not machine["queue"]:
                continue
            job = machine["queue"][0]
            if job["start_at"] > STATE["clock"] or job["remaining"] <= 0:
                continue
            if downtime_at(machine["id"], STATE["clock"]) is not None:
                continue  # A stopped machine produces nothing; the job waits.

            if job["remaining"] == job["units"]:
                log_command("START", job)
            produced = min(machine["units_per_hour"], job["remaining"])
            job["remaining"] -= produced
            if job["remaining"] <= 0:
                job["remaining"] = 0
                log_command("FINISH", job, finished_at=iso(STATE["clock"] + timedelta(hours=1)))
                STATE["history"].append(
                    {
                        "order_id": job["order_id"],
                        "order_name": job.get("order_name", job["order_id"]),
                        "machine_id": machine["id"],
                        # The hour that just ran ends one hour after the
                        # clock value we started this iteration with.
                        "finished_at": iso(STATE["clock"] + timedelta(hours=1)),
                    }
                )
                machine["queue"].pop(0)
                machine["status"] = "done"
                machine["job"] = job["order_id"]
                machine["job_name"] = job.get("order_name", job["order_id"])
                machine["remaining"] = 0
                machine["start_at"] = iso(job["start_at"])

        # 2. Advance the clock by one hour.
        STATE["clock"] += timedelta(hours=1)

        # 3. Activate jobs whose start time has arrived and keep the
        #    dashboard view in sync.
        for machine in MACHINES.values():
            refresh_machine_view(machine)


@app.post("/reset")
def reset():
    """Put the factory back to its starting state. Used by tests and demos.

    An optional body ``{"clock": "2026-12-16T08:00"}`` sets a new start time,
    or ``{"clock": "now"}`` the real current hour. Without a body the clock
    returns to the last start time (with REAL_CLOCK=1: to the real hour).
    """
    data = request.get_json(silent=True) or {}
    value = data.get("clock")
    if value == "now" or (value is None and real_clock_on()):
        STATE["start_clock"] = current_hour()
    elif value is not None:
        STATE["start_clock"] = parse_clock(value)
    reset_clock = STATE["start_clock"]

    STATE["clock"] = reset_clock
    STATE["solar_kw"] = 0.0
    STATE["approvals"].clear()
    STATE["history"].clear()
    STATE["commands"].clear()
    STATE["weather_events"].clear()
    STATE["downtime"].clear()
    record_change("reset", f"factory reset to {iso(reset_clock)}")
    for machine in MACHINES.values():
        machine.update(
            {
                "status": "idle",
                "job": None,
                "job_name": None,
                "remaining": 0,
                "start_at": None,
                "queue": [],
            }
        )
    return jsonify({"reset": True, "clock": iso(STATE["clock"])})


if __name__ == "__main__":
    app.run(port=5000, debug=True)
