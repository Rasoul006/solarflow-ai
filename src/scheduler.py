"""Deterministic production scheduler for SolarFlow AI.

The scheduler has no LLM, no database, and no network calls inside
``build_plan``. It receives the orders, factory settings, solar curves, tariff,
and current time, then returns a Plan dictionary (jobs, totals, order classes).

Two strategies are supported:

* ``solarflow`` first makes a greedy plan (lowest estimated grid cost per
  unit), then improves it with an OR-Tools CP-SAT model that minimises grid
  cost with solar shared between machines hour by hour.
* ``baseline`` is the traditional schedule: earliest deadline first, earliest
  available machine-hours, no solar or tariff preference, no optimisation.

Run a demo from the project root:

    ./venv/bin/python src/scheduler.py --now 2026-12-05T08:00
    ./venv/bin/python src/scheduler.py --now 2026-12-05T08:00 --strategy baseline
"""

from __future__ import annotations

import argparse
import json
import math
from collections import defaultdict
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
FACTORY_FILE = BASE_DIR / "data" / "factory.json"
ORDERS_FILE = BASE_DIR / "data" / "orders.json"
TARIFF_FILE = BASE_DIR / "data" / "tariff.json"

DEFAULT_ASSUMPTIONS = [
    "all datetimes are naive local time in Asia/Amman",
    "jobs start on the hour and end_at is exclusive",
    "a partial last hour still occupies the full machine-hour and uses full power",
    "lower priority numbers are scheduled earlier when deadlines are equal",
    "solar is allocated to running machines in proportion to their power draw",
    "no solar export and no battery; unused solar is lost",
]


def _parse_datetime(value: str | datetime) -> datetime:
    """Accept an ISO string or a datetime and return a naive datetime."""
    if isinstance(value, datetime):
        moment = value
    else:
        moment = datetime.fromisoformat(str(value))
    if moment.tzinfo is not None:
        raise ValueError("timezone-aware datetimes are not supported")
    return moment


def _format_datetime(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M")


def _ceil_hour(moment: datetime) -> datetime:
    """Return the first whole hour at or after ``moment``."""
    whole = moment.replace(minute=0, second=0, microsecond=0)
    return whole if whole >= moment else whole + timedelta(hours=1)


def tariff_periods(tariff: dict) -> list[dict]:
    """The time-of-use periods that apply.

    A tariff either lists ``periods`` directly, or lists ``classes`` (for
    example medium_industry and large_industry) and names the one in use in
    ``customer_class``.
    """
    if "periods" in tariff:
        return tariff["periods"]
    classes = tariff.get("classes", {})
    customer_class = tariff.get("customer_class")
    if customer_class not in classes:
        raise ValueError(
            f"unknown tariff class {customer_class!r}; expected one of {sorted(classes)}"
        )
    return classes[customer_class]


def tariff_for_class(tariff: dict, customer_class: str | None) -> dict:
    """A copy of the tariff set to one customer class (None keeps the default)."""
    if not customer_class:
        return tariff
    selected = dict(tariff)
    selected["customer_class"] = customer_class
    tariff_periods(selected)  # Fail early on an unknown class.
    return selected


def _tariff_price_fils(tariff: dict, moment: datetime) -> int:
    """Return the tariff price in fils/kWh for the hour starting at moment."""
    minutes = moment.hour * 60
    for period in tariff_periods(tariff):
        start_hour, start_minute = map(int, period["start"].split(":"))
        end_hour, end_minute = map(int, period["end"].split(":"))
        start = start_hour * 60 + start_minute
        end = end_hour * 60 + end_minute
        if start < end:
            inside = start <= minutes < end
        else:
            # A period such as 23:00-05:00 crosses midnight.
            inside = minutes >= start or minutes < end
        if inside:
            return int(period["price_fils"])
    raise ValueError(f"no tariff period covers {_format_datetime(moment)}")


def _solar_kw(
    solar_by_date: dict,
    moment: datetime,
    missing_dates: set[str],
    record_missing: bool = True,
) -> float:
    """Return solar kW for one hour. A missing date is treated as zero."""
    date_str = moment.strftime("%Y-%m-%d")
    curve = solar_by_date.get(date_str)
    if not curve:
        if record_missing:
            missing_dates.add(date_str)
        return 0.0

    hour_str = moment.strftime("%Y-%m-%dT%H:00")
    for item in curve:
        if item.get("time") == hour_str:
            try:
                return max(0.0, float(item.get("solar_kw", 0.0)))
            except (TypeError, ValueError):
                return 0.0

    if record_missing:
        missing_dates.add(date_str)
    return 0.0


def _factory_machines(factory: dict) -> list[dict]:
    machines = factory.get("machines")
    if not isinstance(machines, list) or not machines:
        raise ValueError("factory must contain a non-empty 'machines' list")
    for machine in machines:
        if "id" not in machine or "power_kw" not in machine or "units_per_hour" not in machine:
            raise ValueError("every machine needs id, power_kw, and units_per_hour")
        if float(machine["power_kw"]) <= 0 or int(machine["units_per_hour"]) <= 0:
            raise ValueError("machine power and units_per_hour must be positive")
    return machines


def _work_window(factory: dict) -> tuple[int, int]:
    work_hours = factory.get("work_hours", {})
    start = int(work_hours.get("start", 6))
    end = int(work_hours.get("end", 20))
    if not 0 <= start < end <= 24:
        raise ValueError("work_hours must satisfy 0 <= start < end <= 24")
    return start, end


def _build_slots(
    factory: dict,
    solar_by_date: dict,
    tariff: dict,
    start: datetime,
    end: datetime,
    missing_dates: set[str],
) -> list[dict]:
    """Create one slot per machine-hour between start and end."""
    machines = _factory_machines(factory)
    work_start, work_end = _work_window(factory)
    slots = []

    day = start.date()
    last_day = end.date()
    while day <= last_day:
        for hour in range(work_start, work_end):
            slot_start = datetime.combine(day, time(hour=hour))
            if slot_start < start:
                continue
            slot_end = slot_start + timedelta(hours=1)
            if slot_end > end:
                continue
            solar = _solar_kw(
                solar_by_date, slot_start, missing_dates, record_missing=False
            )
            price = _tariff_price_fils(tariff, slot_start)
            for index, machine in enumerate(machines):
                slots.append(
                    {
                        "start": slot_start,
                        "end": slot_end,
                        "machine": machine,
                        "machine_index": index,
                        "solar_kw": solar,
                        "price_fils": price,
                        "used_by": None,
                        "units": 0,
                    }
                )
        day += timedelta(days=1)

    return slots


def _order_id(order: dict) -> str:
    value = order.get("id", order.get("order_id"))
    if not value:
        raise ValueError("every order needs an id")
    return str(value)


def _normalise_orders(orders: list[dict], order_policy: str = "deadline") -> list[dict]:
    normalised = []
    seen = set()
    for order in orders:
        order_id = _order_id(order)
        if order_id in seen:
            raise ValueError(f"duplicate order id {order_id}")
        seen.add(order_id)
        units = int(order["units"])
        if units <= 0:
            raise ValueError(f"order {order_id} must have positive units")
        deadline = _parse_datetime(order["deadline"])
        earliest = order.get("earliest_start")
        fixed = order.get("fixed_start")
        release = _parse_datetime(earliest) if earliest else None
        fixed_at = _parse_datetime(fixed) if fixed else None
        if fixed_at is not None:
            if fixed_at.minute or fixed_at.second:
                raise ValueError(f"order {order_id} fixed start must be on the hour")
            release = fixed_at
        if release is not None and release >= deadline:
            raise ValueError(f"order {order_id} must be able to start before its deadline")
        normalised.append(
            {
                "id": order_id,
                "name": str(order.get("name") or order_id),
                "units": units,
                "deadline": deadline,
                "priority": int(order.get("priority", 2)),
                "release": release,
                "fixed": fixed_at,
            }
        )

    if order_policy == "priority":
        # Alternative: most important orders claim capacity first, even if a
        # less important order has an earlier deadline.
        return sorted(normalised, key=lambda item: (item["priority"], item["deadline"], item["id"]))
    # Earliest deadline first. Priority breaks ties; lower number is higher
    # priority. The id makes the result deterministic.
    return sorted(normalised, key=lambda item: (item["deadline"], item["priority"], item["id"]))


def _opens(slot: dict, release: datetime | None) -> bool:
    """True when the slot is not before the order's earliest start."""
    return release is None or slot["start"] >= release


def _capacity_before(slots: list[dict], deadline: datetime,
                     release: datetime | None = None) -> int:
    return sum(
        int(slot["machine"]["units_per_hour"])
        for slot in slots
        if slot["used_by"] is None and slot["end"] <= deadline and _opens(slot, release)
    )


def _drop_downtime(slots: list[dict], downtime: list[dict] | None, horizon_end: datetime) -> int:
    """Remove machine-hours when a machine is down (broken or in maintenance).

    Each entry has machine_id, start_at, and end_at (None: until further
    notice). Returns how many machine-hours were removed.
    """
    if not downtime:
        return 0
    windows: dict[str, list[tuple[datetime, datetime]]] = defaultdict(list)
    for item in downtime:
        start = _parse_datetime(item["start_at"])
        end = _parse_datetime(item["end_at"]) if item.get("end_at") else horizon_end
        windows[str(item["machine_id"])].append((start, end))
    kept = []
    removed = 0
    for slot in slots:
        down = any(
            start < slot["end"] and slot["start"] < end
            for start, end in windows.get(str(slot["machine"]["id"]), [])
        )
        if down:
            removed += 1
        else:
            kept.append(slot)
    slots[:] = kept
    return removed


def _is_plan_slot(slot: dict) -> bool:
    """True when the slot holds a job of this plan (not busy, not an estimate)."""
    used_by = slot["used_by"]
    return used_by is not None and not str(used_by).startswith(("estimate:", "busy:"))


def _load_by_hour(slots: list[dict]) -> dict[datetime, float]:
    """Machine load already placed in each hour.

    Includes this plan's jobs and jobs already queued in the controller, so a
    new block does not count on solar that another machine already uses.
    """
    load = defaultdict(float)
    for slot in slots:
        if slot["used_by"] is not None and not str(slot["used_by"]).startswith("estimate:"):
            load[slot["start"]] += float(slot["machine"]["power_kw"])
    return load


def _mark_busy(slots: list[dict], busy: list[dict] | None) -> int:
    """Block machine-hours that the controller has already queued.

    Returns how many slots were blocked.
    """
    if not busy:
        return 0
    intervals: dict[str, list[tuple[datetime, datetime, str]]] = defaultdict(list)
    for item in busy:
        start = _parse_datetime(item["start_at"])
        end = _parse_datetime(item["end_at"])
        if end <= start:
            raise ValueError("busy intervals must end after they start")
        intervals[str(item["machine_id"])].append(
            (start, end, str(item.get("order_id", "queued")))
        )

    blocked = 0
    for slot in slots:
        for start, end, order_id in intervals.get(str(slot["machine"]["id"]), []):
            if start < slot["end"] and slot["start"] < end:
                slot["used_by"] = f"busy:{order_id}"
                blocked += 1
                break
    return blocked


def _estimated_block_cost(
    block: list[dict],
    remaining: int,
    load: dict[datetime, float],
) -> tuple[float, float, float, int]:
    """Estimate grid cost, grid energy, and total energy per unit for a block.

    Solar already used by other running machines in the same hour is not
    available again. A partial last hour still uses full power, so a block
    that wastes machine-time costs more per unit.
    """
    machine = block[0]["machine"]
    power = float(machine["power_kw"])
    uph = int(machine["units_per_hour"])
    units = min(len(block) * uph, remaining)
    cost_fils = 0.0
    grid_kwh = 0.0
    for slot in block:
        free_solar = max(0.0, float(slot["solar_kw"]) - load[slot["start"]])
        grid = max(0.0, power - free_solar)
        grid_kwh += grid
        cost_fils += grid * int(slot["price_fils"])
    energy_kwh = power * len(block)
    return cost_fils / units, grid_kwh / units, energy_kwh / units, units


def _candidate_blocks(
    remaining: int,
    slots: list[dict],
    deadline: datetime,
    release: datetime | None = None,
) -> list[list[dict]]:
    """Return contiguous free blocks that could produce some of this order."""
    by_machine = defaultdict(list)
    for slot in slots:
        if slot["end"] <= deadline and _opens(slot, release):
            by_machine[slot["machine"]["id"]].append(slot)
    for machine_slots in by_machine.values():
        machine_slots.sort(key=lambda item: item["start"])

    candidates = []
    for machine_slots in by_machine.values():
        uph = int(machine_slots[0]["machine"]["units_per_hour"]) if machine_slots else 1
        needed = max(1, math.ceil(remaining / uph))
        for index, first in enumerate(machine_slots):
            if first["used_by"] is not None:
                continue
            run = []
            for slot in machine_slots[index:]:
                if slot["used_by"] is not None:
                    break
                if run and slot["start"] != run[-1]["end"]:
                    break
                run.append(slot)
            if not run:
                continue
            # If the free run can cover everything left, use just the hours
            # needed. Otherwise take the whole run and continue next round.
            candidates.append(run[: min(len(run), needed)])

    return candidates


def _free_capacity_by_machine(slots: list[dict], deadline: datetime,
                              release: datetime | None = None) -> dict[str, int]:
    """Units each machine could still make in its free hours before deadline."""
    capacity: dict[str, int] = defaultdict(int)
    for slot in slots:
        if slot["used_by"] is None and slot["end"] <= deadline and _opens(slot, release):
            capacity[slot["machine"]["id"]] += int(slot["machine"]["units_per_hour"])
    return capacity


def _allowed_machines(
    slots: list[dict],
    deadline: datetime,
    remaining: int,
    used: list[str],
    max_machines: int | None,
    release: datetime | None = None,
) -> set[str] | None:
    """Machines this order may still use, or None for no limit.

    With a limit, a new machine is only allowed when the machines already
    used, plus the new one, plus the best of the machines still allowed after
    it, can cover what is left. That keeps the greedy pass from starting an
    order on a machine that can never finish it.
    """
    if max_machines is None:
        return None
    if len(used) >= max_machines:
        return set(used)
    capacity = _free_capacity_by_machine(slots, deadline, release)
    used_capacity = sum(capacity.get(machine, 0) for machine in used)
    allowed = set(used)
    unused = [machine for machine in capacity if machine not in used]
    spare = max_machines - len(used) - 1
    for machine in unused:
        others = sorted(
            (capacity[other] for other in unused if other != machine), reverse=True
        )[:spare]
        if used_capacity + capacity[machine] + sum(others) >= remaining:
            allowed.add(machine)
    return allowed


def _reserve_slots_for_order(
    order: dict,
    slots: list[dict],
    strategy: str,
    deadline: datetime,
    max_machines: int | None = None,
) -> bool:
    """Reserve contiguous blocks for an order. Return False if capacity is short.

    ``max_machines`` limits how many different machines one order may use.
    A failed reservation is rolled back, so it never leaves half an order
    in the slots.
    """
    release = order.get("release")
    eligible = [
        slot for slot in slots
        if slot["used_by"] is None and slot["end"] <= deadline and _opens(slot, release)
    ]
    if sum(int(slot["machine"]["units_per_hour"]) for slot in eligible) < order["units"]:
        return False

    reserved: list[dict] = []
    used_machines: list[str] = []

    def rollback() -> bool:
        for slot in reserved:
            slot["used_by"] = None
            slot["units"] = 0
        return False

    remaining = order["units"]
    if order.get("fixed") is not None:
        # The order must start exactly at its fixed time: take the best free
        # machine at that hour and run as long as it can from there.
        first = _fixed_start_block(order, slots, strategy, deadline)
        if first is None:
            return False
        uph = int(first[0]["machine"]["units_per_hour"])
        used_machines.append(first[0]["machine"]["id"])
        for slot in first:
            if remaining <= 0:
                break
            produced = min(uph, remaining)
            slot["used_by"] = order["id"]
            slot["units"] = produced
            reserved.append(slot)
            remaining -= produced
    while remaining > 0:
        load = _load_by_hour(slots)
        candidates = _candidate_blocks(remaining, slots, deadline, release)
        allowed = _allowed_machines(
            slots, deadline, remaining, used_machines, max_machines, release
        )
        if allowed is not None:
            candidates = [
                block for block in candidates if block[0]["machine"]["id"] in allowed
            ]
        if not candidates:
            return rollback()

        def score(block: list[dict]) -> tuple:
            if strategy == "baseline":
                return (
                    block[0]["start"],
                    block[0]["machine_index"],
                    -len(block),
                )
            cost_per_unit, grid_per_unit, energy_per_unit, units = (
                _estimated_block_cost(block, remaining, load)
            )
            # Lower grid cost first. When two blocks are equally free, use
            # less total energy so the leftover solar stays available for
            # other orders, then prefer bigger blocks (fewer jobs).
            return (
                round(cost_per_unit, 9),
                round(grid_per_unit, 9),
                round(energy_per_unit, 9),
                -units,
                block[0]["start"],
                block[0]["machine_index"],
            )

        block = min(candidates, key=score)
        uph = int(block[0]["machine"]["units_per_hour"])
        machine_id = block[0]["machine"]["id"]
        if machine_id not in used_machines:
            used_machines.append(machine_id)
        for slot in block:
            if remaining <= 0:
                break
            produced = min(uph, remaining)
            slot["used_by"] = order["id"]
            slot["units"] = produced
            reserved.append(slot)
            remaining -= produced

    return True


def _fixed_start_block(
    order: dict, slots: list[dict], strategy: str, deadline: datetime
) -> list[dict] | None:
    """The best free run of machine-hours that starts exactly at the fixed time."""
    fixed = order["fixed"]
    runs = []
    for first in slots:
        if first["start"] != fixed or first["used_by"] is not None or first["end"] > deadline:
            continue
        machine_id = first["machine"]["id"]
        uph = int(first["machine"]["units_per_hour"])
        needed = max(1, math.ceil(order["units"] / uph))
        same = sorted(
            (s for s in slots if s["machine"]["id"] == machine_id and s["start"] >= fixed),
            key=lambda item: item["start"],
        )
        run = []
        for slot in same:
            if slot["used_by"] is not None or slot["end"] > deadline:
                break
            if run and slot["start"] != run[-1]["end"]:
                break
            run.append(slot)
            if len(run) >= needed:
                break
        runs.append(run)
    if not runs:
        return None

    def score(run: list[dict]) -> tuple:
        uph = int(run[0]["machine"]["units_per_hour"])
        covered = min(len(run) * uph, order["units"])
        if strategy == "baseline":
            return (-covered, run[0]["machine_index"])
        load = _load_by_hour(slots)
        cost, grid, energy, _ = _estimated_block_cost(run, order["units"], load)
        return (-covered, round(cost, 9), round(grid, 9), round(energy, 9), run[0]["machine_index"])

    return min(runs, key=score)


# How long OR-Tools may search, in CP-SAT "deterministic seconds". A
# deterministic limit (not wall-clock time) gives the same plan on every run
# and every computer for the same inputs.
ORTOOLS_DETERMINISTIC_TIME = 1.5
# Eight interleaved workers: faster than one, and still deterministic
# (interleave_search makes the parallel search repeatable on any computer).
ORTOOLS_WORKERS = 8
# Objective weights. Grid cost dominates; the others only break ties.
_COST_WEIGHT = 100     # per (fils/kWh x 0.1 kW) of grid draw
_START_WEIGHT = 10000  # per machine start: about 10 fils, a small changeover cost
_TENTH_KW = 10         # power is modelled in tenths of a kW as integers
# Solar first: every grid kWh also costs this many "penalty" fils in the
# objective (not in the reported cost). A plan that draws less from the grid
# wins when it costs at most this much more per grid kWh saved.
GRID_PENALTY_FILS = 30


def _optimize_with_ortools(
    slots: list[dict],
    orders: list[dict],
    deadlines: dict[str, datetime],
    max_machines: int | None,
    releases: dict[str, datetime | None] | None = None,
) -> dict:
    """Improve the greedy plan with an OR-Tools CP-SAT model.

    The greedy reservation in ``slots`` is a feasible starting point (a
    solver hint). The model may move each order to any free machine-hour
    before its deadline (for a late order: no later than its greedy finish),
    keeps one order per machine-hour and the per-order machine limit, and
    minimises grid cost. Grid draw in an hour is the total load (including
    jobs already queued in the controller) minus that hour's solar, never
    below zero, so solar is shared between machines exactly as the energy
    figures count it. Afterwards each machine's chosen hours are handed out
    earliest deadline first, which keeps every order in as few, long jobs as
    possible without changing any hour's load (and so any cost).

    Returns a summary dict. ``slots`` are only changed when the solver
    finds a solution at least as good as the greedy one.
    """
    summary: dict = {"engine": "greedy", "status": "not_run"}
    if not orders:
        return summary
    try:
        from ortools.sat.python import cp_model
    except ImportError:
        summary["status"] = "ortools_not_installed"
        return summary

    order_ids = [order["id"] for order in orders]
    plan_ids = set(order_ids)
    releases = releases or {}
    units = {order["id"]: order["units"] for order in orders}
    latest = max(deadlines.values())
    pool = [
        slot
        for slot in slots
        if (slot["used_by"] is None or slot["used_by"] in plan_ids)
        and slot["end"] <= latest
    ]
    if not pool:
        return summary

    def power10(slot: dict) -> int:
        return int(round(float(slot["machine"]["power_kw"]) * _TENTH_KW))

    # Load from jobs already queued in the controller, per hour.
    fixed_load: dict[datetime, int] = defaultdict(int)
    for slot in slots:
        # Jobs already queued, and orders this plan keeps where they are
        # (fixed start), are load the solver cannot move.
        held = _is_plan_slot(slot) and slot["used_by"] not in plan_ids
        if str(slot["used_by"]).startswith("busy:") or held:
            fixed_load[slot["start"]] += power10(slot)

    model = cp_model.CpModel()
    x: dict[tuple[str, int], Any] = {}
    for index, slot in enumerate(pool):
        for order_id in order_ids:
            if slot["end"] <= deadlines[order_id] and _opens(slot, releases.get(order_id)):
                x[order_id, index] = model.new_bool_var(f"x_{order_id}_{index}")

    # One order per machine-hour.
    by_slot: dict[int, list] = defaultdict(list)
    for (order_id, index), var in x.items():
        by_slot[index].append(var)
    for variables in by_slot.values():
        if len(variables) > 1:
            model.add_at_most_one(variables)

    # Every order gets enough units.
    for order_id in order_ids:
        terms = [
            int(pool[index]["machine"]["units_per_hour"]) * var
            for (oid, index), var in x.items()
            if oid == order_id
        ]
        if not terms:
            summary["status"] = "no_capacity"
            return summary
        model.add(sum(terms) >= units[order_id])

    # Optional limit on machines per order.
    if max_machines is not None:
        for order_id in order_ids:
            machine_vars = {}
            for (oid, index), var in x.items():
                if oid != order_id:
                    continue
                machine_id = pool[index]["machine"]["id"]
                if machine_id not in machine_vars:
                    machine_vars[machine_id] = model.new_bool_var(f"y_{order_id}_{machine_id}")
                model.add_implication(var, machine_vars[machine_id])
            model.add(sum(machine_vars.values()) <= max_machines)

    hour_info = {slot["start"]: (float(slot["solar_kw"]), int(slot["price_fils"])) for slot in pool}

    # Grid draw per hour: g >= load - solar, g >= 0.
    by_hour: dict[datetime, list[tuple[int, Any]]] = defaultdict(list)
    for (order_id, index), var in x.items():
        by_hour[pool[index]["start"]].append((power10(pool[index]), var))
    cost_terms = []
    for hour, entries in by_hour.items():
        solar_kw, price = hour_info[hour]
        solar10 = int(math.floor(solar_kw * _TENTH_KW))
        max_load = fixed_load[hour] + sum(power for power, _ in entries)
        grid = model.new_int_var(0, max_load, f"g_{hour:%m%d%H}")
        model.add(grid >= fixed_load[hour] + sum(power * var for power, var in entries) - solar10)
        cost_terms.append((price + GRID_PENALTY_FILS) * grid)

    # Machine starts: a machine that runs in an hour after standing still
    # (or at the start of a shift) costs a small changeover penalty. One
    # variable per machine-hour keeps the model small, and fewer starts mean
    # fewer, longer jobs.
    on_terms: dict[int, list] = defaultdict(list)
    for (order_id, index), var in x.items():
        on_terms[index].append(var)
    by_machine: dict[str, list[int]] = defaultdict(list)
    for index in on_terms:
        by_machine[pool[index]["machine"]["id"]].append(index)
    start_terms = []
    for indexes in by_machine.values():
        indexes.sort(key=lambda i: pool[i]["start"])
        previous = None
        for index in indexes:
            start = model.new_bool_var(f"start_{index}")
            running = sum(on_terms[index])
            if previous is not None and pool[previous]["end"] == pool[index]["start"]:
                model.add(start >= running - sum(on_terms[previous]))
            else:
                model.add(start >= running)
            start_terms.append(start)
            previous = index

    # Machine-hours used: a tiny tie-break against needless extra hours.
    energy_terms = [power10(pool[index]) * var for (order_id, index), var in x.items()]

    model.minimize(
        _COST_WEIGHT * sum(cost_terms) + _START_WEIGHT * sum(start_terms) + sum(energy_terms)
    )

    # The greedy plan as a hint: the solver starts from it and only improves.
    for (order_id, index), var in x.items():
        model.add_hint(var, 1 if pool[index]["used_by"] == order_id else 0)

    solver = cp_model.CpSolver()
    solver.parameters.num_workers = ORTOOLS_WORKERS
    solver.parameters.interleave_search = True
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = ORTOOLS_DETERMINISTIC_TIME
    status = solver.solve(model)
    status_name = solver.status_name(status)
    summary["status"] = status_name.lower()
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return summary

    # Write the solver's assignment back into the slots, filling each
    # order's chosen hours in time order. Hours the order no longer needs
    # (the last one can be spare) stay free.
    for slot in pool:
        if slot["used_by"] in plan_ids:
            slot["used_by"] = None
            slot["units"] = 0
    chosen: dict[str, list[dict]] = defaultdict(list)
    for (order_id, index), var in x.items():
        if solver.value(var):
            chosen[order_id].append(pool[index])
    chosen = _relabel_contiguous(chosen, deadlines, releases)
    for order_id in order_ids:
        remaining = units[order_id]
        for slot in sorted(chosen[order_id], key=lambda s: (s["start"], s["machine_index"])):
            if remaining <= 0:
                break
            produced = min(int(slot["machine"]["units_per_hour"]), remaining)
            slot["used_by"] = order_id
            slot["units"] = produced
            remaining -= produced

    summary["engine"] = "ortools-cp-sat"
    return summary


def _earliest_finish(
    order: dict,
    slots: list[dict],
    work_start: datetime,
) -> datetime | None:
    """Estimate the earliest finish by filling the earliest free slots.

    This is used only for infeasible orders. It never adds jobs to the plan.
    The slots are marked used so several infeasible orders do not claim the
    same capacity in their estimates.
    """
    remaining = order["units"]
    last_end = None
    for slot in sorted(slots, key=lambda item: (item["start"], item["machine_index"])):
        if slot["used_by"] is not None or slot["start"] < work_start:
            continue
        if not _opens(slot, order.get("release")):
            continue
        produced = min(int(slot["machine"]["units_per_hour"]), remaining)
        slot["used_by"] = f"estimate:{order['id']}"
        slot["units"] = produced
        remaining -= produced
        last_end = slot["end"]
        if remaining <= 0:
            return last_end
    return None


def _merge_jobs(slots: list[dict]) -> list[dict]:
    """Turn reserved machine-hours into contiguous jobs."""
    grouped = defaultdict(list)
    for slot in slots:
        if not _is_plan_slot(slot):
            continue
        grouped[(slot["used_by"], slot["machine"]["id"])].append(slot)

    jobs = []
    for (order_id, machine_id), machine_slots in grouped.items():
        machine_slots.sort(key=lambda item: item["start"])
        current = []
        for slot in machine_slots:
            if not current or slot["start"] == current[-1]["end"]:
                current.append(slot)
                continue
            jobs.append(_job_from_slots(order_id, machine_id, current))
            current = [slot]
        if current:
            jobs.append(_job_from_slots(order_id, machine_id, current))

    jobs.sort(key=lambda item: (item["start_at"], item["machine_id"], item["order_id"]))
    return jobs


def _job_from_slots(order_id: str, machine_id: str, slots: list[dict]) -> dict:
    return {
        "machine_id": machine_id,
        "order_id": order_id,
        "units": sum(int(slot["units"]) for slot in slots),
        "start_at": _format_datetime(slots[0]["start"]),
        "end_at": _format_datetime(slots[-1]["end"]),
    }


def _energy_metrics(
    jobs: list[dict],
    factory: dict,
    solar_by_date: dict,
    tariff: dict,
    missing_dates: set[str],
) -> dict[str, dict]:
    """Calculate per-order solar, grid, cost, and CO2 from the finished jobs."""
    machine_by_id = {machine["id"]: machine for machine in _factory_machines(factory)}
    emission_factor = float(tariff.get("emission_factor_kg_per_kwh", 0.4585))

    # One entry per machine-hour: (order_id, power_kw).
    hourly: dict[datetime, list[tuple[str, float]]] = defaultdict(list)
    for job in jobs:
        start = _parse_datetime(job["start_at"])
        end = _parse_datetime(job["end_at"])
        power = float(machine_by_id[job["machine_id"]]["power_kw"])
        moment = start
        while moment < end:
            hourly[moment].append((job["order_id"], power))
            moment += timedelta(hours=1)

    metrics = defaultdict(
        lambda: {"solar_kwh": 0.0, "grid_kwh": 0.0, "cost_jod": 0.0, "co2_kg": 0.0}
    )
    for moment, entries in hourly.items():
        total_load = sum(power for _, power in entries)
        if total_load <= 0:
            continue
        solar_available = min(_solar_kw(solar_by_date, moment, missing_dates), total_load)
        price = _tariff_price_fils(tariff, moment)
        for order_id, power in entries:
            share = power / total_load
            solar = solar_available * share
            grid = power - solar
            metrics[order_id]["solar_kwh"] += solar
            metrics[order_id]["grid_kwh"] += grid
            metrics[order_id]["cost_jod"] += grid * price / 1000.0
            metrics[order_id]["co2_kg"] += grid * emission_factor

    return metrics


def _round(value: float, digits: int) -> float:
    return round(float(value) + 0.0, digits)


def build_plan(
    orders: list[dict],
    factory: dict,
    solar_by_date: dict,
    tariff: dict,
    now: datetime,
    strategy: str = "solarflow",
    busy: list[dict] | None = None,
    order_policy: str = "deadline",
    allow_late: bool = False,
    max_machines_per_order: int | None = None,
    optimizer: str = "ortools",
    downtime: list[dict] | None = None,
) -> dict:
    """Build a deterministic production plan.

    Args:
        orders: Active orders as dictionaries with id, units, deadline, priority.
        factory: The dictionary returned by the controller's GET /config.
        solar_by_date: Mapping of YYYY-MM-DD to 24 {"time", "solar_kw"} entries.
        tariff: The dictionary loaded from data/tariff.json.
        now: The controller's simulated clock as a naive datetime.
        strategy: "solarflow" or "baseline".
        busy: Optional jobs already queued in the controller, as dictionaries
            with machine_id, start_at, and end_at. Those machine-hours are
            kept free so the new plan never overlaps the existing queue.
        order_policy: "deadline" (earliest deadline first, the default) or
            "priority" (highest priority first). Used to build alternatives.
        allow_late: When True, an order that cannot meet its deadline is
            still scheduled as early as possible after it and marked late,
            instead of being left out as infeasible. With the deadline policy
            late orders are placed after all others, so they never make
            another order late; with the priority policy they are placed in
            priority order. Used for alternatives.
        max_machines_per_order: The most machines one order may use (None
            means no limit). 1 keeps each order on one production line; 2
            lets an order be split across two machines.
        optimizer: "ortools" (default) improves the solarflow plan with an
            OR-Tools CP-SAT model after the greedy pass; "greedy" skips it.
            The baseline never uses the optimizer.
        downtime: Optional machine stops (broken or in maintenance), as
            dictionaries with machine_id, start_at, and end_at (None means
            until further notice). Nothing is planned on a stopped machine.

    Orders may carry ``earliest_start`` (do not start before) and
    ``fixed_start`` (start exactly then); both are respected by every
    strategy.

    Every scheduled order gets an ``energy_class``: "A" on time on solar
    alone, "B" on time but needs grid power, "C" late. Infeasible orders
    are class C too.
    """
    if strategy not in ("solarflow", "baseline"):
        raise ValueError("strategy must be 'solarflow' or 'baseline'")
    if order_policy not in ("deadline", "priority"):
        raise ValueError("order_policy must be 'deadline' or 'priority'")
    if optimizer not in ("ortools", "greedy"):
        raise ValueError("optimizer must be 'ortools' or 'greedy'")
    if max_machines_per_order is not None and int(max_machines_per_order) < 1:
        raise ValueError("max_machines_per_order must be at least 1")
    limit = int(max_machines_per_order) if max_machines_per_order is not None else None

    now = _parse_datetime(now)
    normalised_orders = _normalise_orders(orders, order_policy)
    assumptions = list(DEFAULT_ASSUMPTIONS)
    if strategy == "baseline":
        assumptions.append(
            "baseline uses the earliest available machine-hour and ignores solar and tariff preferences"
        )
    else:
        assumptions.append(
            "solarflow picks the block with the lowest estimated grid cost per unit, "
            "counting solar already used by other machines in that hour"
        )

    missing_dates: set[str] = set()
    if not normalised_orders:
        return {
            "jobs": [],
            "orders": [],
            "totals": {
                "solar_kwh": 0.0,
                "grid_kwh": 0.0,
                "cost_jod": 0.0,
                "co2_kg": 0.0,
                "on_time": 0,
                "late": 0,
                "late_hours": 0,
                "class_a": 0,
                "class_b": 0,
                "class_c": 0,
            },
            "infeasible": [],
            "assumptions": assumptions,
            "engine": "greedy",
        }
    if order_policy == "priority":
        assumptions.append("orders are planned highest priority first, then by deadline")
    if allow_late:
        assumptions.append(
            "orders that cannot meet their deadline are scheduled as early as possible after it and marked late"
        )
    if limit is not None:
        assumptions.append(
            f"each order uses at most {limit} machine{'s' if limit > 1 else ''}"
        )

    start = _ceil_hour(now)
    max_deadline = max(order["deadline"] for order in normalised_orders)
    # Extra days let us estimate an earliest finish for infeasible orders.
    horizon_end = max(max_deadline, start) + timedelta(days=30)
    slots = _build_slots(factory, solar_by_date, tariff, start, horizon_end, missing_dates)
    stopped = _drop_downtime(slots, downtime, horizon_end)
    if stopped:
        machines_down = sorted({str(item["machine_id"]) for item in downtime or []})
        assumptions.append(
            f"{', '.join(machines_down)} stopped: {stopped} machine-hour(s) are not used"
        )
    blocked = _mark_busy(slots, busy)
    if blocked:
        assumptions.append(
            f"{blocked} machine-hour(s) already queued in the controller were kept free"
        )
        assumptions.append(
            "energy totals cover this plan's jobs only; already-queued jobs are not re-counted"
        )

    scheduled_orders = []
    infeasible_orders = []
    for order in normalised_orders:
        if _capacity_before(slots, order["deadline"], order["release"]) < order["units"]:
            reason = (
                f"not enough machine-hours before deadline "
                f"{_format_datetime(order['deadline'])}"
            )
            if order["release"] is not None:
                reason += f" when starting no earlier than {_format_datetime(order['release'])}"
        elif order["fixed"] is not None and _fixed_start_block(
            order, slots, strategy, order["deadline"]
        ) is None:
            reason = (
                f"no machine is free at the fixed start {_format_datetime(order['fixed'])}"
            )
        elif not _reserve_slots_for_order(order, slots, strategy, order["deadline"], limit):
            reason = "planning failed to reserve enough machine-hours"
        else:
            scheduled_orders.append(order)
            continue

        # Late delivery. With the priority policy the late order claims the
        # earliest capacity at once, even if later orders slip. Otherwise it
        # waits until every other order is placed, so it does not make them
        # late too.
        if allow_late and order_policy == "priority":
            if _reserve_slots_for_order(order, slots, "baseline", horizon_end, limit):
                scheduled_orders.append(order)
                continue
        infeasible_orders.append((order, reason))

    if allow_late and order_policy != "priority":
        still_infeasible = []
        for order, reason in infeasible_orders:
            if _reserve_slots_for_order(order, slots, "baseline", horizon_end, limit):
                scheduled_orders.append(order)
            else:
                still_infeasible.append((order, reason))
        infeasible_orders = still_infeasible

    engine = "greedy"
    if strategy == "solarflow" and optimizer == "ortools" and scheduled_orders:
        engine = _refine_with_ortools(
            slots, scheduled_orders, factory, solar_by_date, tariff, limit, assumptions
        )

    # Estimate infeasible finishes only after every feasible order has had a
    # chance to reserve capacity. The estimate marks slots as used, so it must
    # not run while later orders are still being scheduled.
    infeasible = []
    for order, reason in infeasible_orders:
        earliest = _earliest_finish(order, slots, start)
        infeasible.append(
            {
                "order_id": order["id"],
                "name": order["name"],
                "reason": reason,
                "earliest_finish": _format_datetime(earliest) if earliest else None,
            }
        )

    jobs = _merge_jobs(slots)
    metrics = _energy_metrics(jobs, factory, solar_by_date, tariff, missing_dates)

    jobs_by_order = defaultdict(list)
    for job in jobs:
        jobs_by_order[job["order_id"]].append(job)

    order_rows = []
    for order in scheduled_orders:
        order_jobs = jobs_by_order.get(order["id"], [])
        finish = max(_parse_datetime(job["end_at"]) for job in order_jobs)
        order_metrics = metrics[order["id"]]
        status = "on_time" if finish <= order["deadline"] else "late"
        grid_kwh = _round(order_metrics["grid_kwh"], 2)
        if status == "late":
            energy_class = "C"
        elif grid_kwh == 0:
            energy_class = "A"
        else:
            energy_class = "B"
        row = {
            "id": order["id"],
            "name": order["name"],
            "units": order["units"],
            "deadline": _format_datetime(order["deadline"]),
            "finish_at": _format_datetime(finish),
            "status": status,
            "energy_class": energy_class,
            "solar_kwh": _round(order_metrics["solar_kwh"], 2),
            "grid_kwh": grid_kwh,
            "cost_jod": _round(order_metrics["cost_jod"], 3),
            "co2_kg": _round(order_metrics["co2_kg"], 2),
        }
        if status == "late":
            row["late_hours"] = int((finish - order["deadline"]).total_seconds() // 3600)
        if order["fixed"] is not None:
            row["fixed_start"] = _format_datetime(order["fixed"])
        elif order["release"] is not None:
            row["earliest_start"] = _format_datetime(order["release"])
        row["start_at"] = min(job["start_at"] for job in order_jobs)
        order_rows.append(row)

    for date_str in sorted(missing_dates):
        assumptions.append(
            f"solar forecast missing for {date_str}; that date was treated as zero solar"
        )

    totals = {
        "solar_kwh": _round(sum(row["solar_kwh"] for row in order_rows), 2),
        "grid_kwh": _round(sum(row["grid_kwh"] for row in order_rows), 2),
        "cost_jod": _round(sum(row["cost_jod"] for row in order_rows), 3),
        "co2_kg": _round(sum(row["co2_kg"] for row in order_rows), 2),
        "on_time": sum(1 for row in order_rows if row["status"] == "on_time"),
        "late": sum(1 for row in order_rows if row["status"] == "late"),
        "late_hours": sum(row.get("late_hours", 0) for row in order_rows),
        "class_a": sum(1 for row in order_rows if row["energy_class"] == "A"),
        "class_b": sum(1 for row in order_rows if row["energy_class"] == "B"),
        "class_c": sum(1 for row in order_rows if row["energy_class"] == "C") + len(infeasible),
    }
    assumptions.append(
        "class A = on time on solar alone; B = on time but needs grid power; "
        "C = late or cannot meet its deadline"
    )

    return {
        "jobs": jobs,
        "orders": order_rows,
        "totals": totals,
        "infeasible": infeasible,
        "assumptions": assumptions,
        "engine": engine,
    }


def _relabel_contiguous(
    chosen: dict[str, list[dict]],
    deadlines: dict[str, datetime],
    releases: dict[str, datetime | None] | None = None,
) -> dict[str, list[dict]]:
    """Hand each machine's chosen hours to orders earliest deadline first.

    The energy, cost, and CO2 of a plan depend only on which machine-hours
    run, not on which order runs in them (one machine always draws the same
    power). So on each machine the hours are kept and only the order labels
    are reordered: every order keeps its number of hours on that machine.
    Hour by hour, the order with the earliest deadline among those allowed to
    start by then (earliest start) takes the hour. For one-hour pieces this
    meets every deadline that any assignment of the same hours met, and it
    never runs an order before its earliest start. The result has fewer,
    longer jobs.
    """
    releases = releases or {}
    per_machine: dict[str, list[dict]] = defaultdict(list)
    counts: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for order_id, order_slots in chosen.items():
        for slot in order_slots:
            machine_id = slot["machine"]["id"]
            per_machine[machine_id].append(slot)
            counts[machine_id][order_id] += 1
    result: dict[str, list[dict]] = defaultdict(list)
    for machine_id, machine_slots in per_machine.items():
        machine_slots.sort(key=lambda slot: slot["start"])
        left = dict(counts[machine_id])
        previous = None
        for slot in machine_slots:
            ready = [
                oid for oid, count in left.items()
                if count > 0 and _opens(slot, releases.get(oid))
            ]
            # Keep running the previous order while it is among the most
            # urgent ones, so jobs stay long.
            ready.sort(key=lambda oid: (deadlines[oid], oid != previous, oid))
            order_id = ready[0]
            result[order_id].append(slot)
            left[order_id] -= 1
            previous = order_id
    return result


def _plan_grid_cost(slots: list[dict], factory: dict, solar_by_date: dict, tariff: dict) -> float:
    metrics = _energy_metrics(_merge_jobs(slots), factory, solar_by_date, tariff, set())
    return sum(item["cost_jod"] for item in metrics.values())


def _refine_with_ortools(
    slots: list[dict],
    scheduled_orders: list[dict],
    factory: dict,
    solar_by_date: dict,
    tariff: dict,
    limit: int | None,
    assumptions: list[str],
) -> str:
    """Run the OR-Tools stage and keep its result only if it is no worse."""
    finish: dict[str, datetime] = {}
    for slot in slots:
        if _is_plan_slot(slot):
            order_id = slot["used_by"]
            finish[order_id] = max(finish.get(order_id, slot["end"]), slot["end"])
    # An on-time order must stay on time; a late order may not get later.
    deadlines = {
        order["id"]: max(order["deadline"], finish.get(order["id"], order["deadline"]))
        for order in scheduled_orders
    }
    releases = {order["id"]: order.get("release") for order in scheduled_orders}
    movable = [order for order in scheduled_orders if order.get("fixed") is None]
    snapshot = [(slot["used_by"], slot["units"]) for slot in slots]
    greedy_cost = _plan_grid_cost(slots, factory, solar_by_date, tariff)
    if greedy_cost <= 0:
        assumptions.append(
            "the greedy plan already needs no grid power, so OR-Tools CP-SAT was not needed"
        )
        return "greedy"
    if not movable:
        assumptions.append("every order has a fixed start, so OR-Tools CP-SAT was not needed")
        return "greedy"
    summary = _optimize_with_ortools(
        slots, movable, {oid: deadlines[oid] for oid in (o["id"] for o in movable)},
        limit, releases,
    )
    if summary["engine"] != "ortools-cp-sat":
        assumptions.append(
            f"OR-Tools CP-SAT did not run ({summary['status']}); the greedy plan is used"
        )
        return "greedy"
    if _plan_grid_cost(slots, factory, solar_by_date, tariff) > greedy_cost + 1e-9:
        for slot, (used_by, units) in zip(slots, snapshot):
            slot["used_by"], slot["units"] = used_by, units
        assumptions.append(
            "OR-Tools CP-SAT found no cheaper plan than the greedy pass; the greedy plan is used"
        )
        return "greedy"
    assumptions.append(
        f"the plan was optimised with OR-Tools CP-SAT ({summary['status']}): minimum grid "
        "cost with solar shared between machines, starting from the greedy plan"
    )
    return "ortools-cp-sat"


def evaluate_jobs(
    jobs: list[dict],
    factory: dict,
    solar_by_date: dict,
    tariff: dict,
) -> dict:
    """Energy totals for fixed jobs under a given solar forecast.

    Used to re-check an approved plan against a newer forecast: the jobs
    stay the same, only the solar curve changes.
    """
    missing: set[str] = set()
    metrics = _energy_metrics(jobs, factory, solar_by_date, tariff, missing)
    totals = {
        "solar_kwh": _round(sum(m["solar_kwh"] for m in metrics.values()), 2),
        "grid_kwh": _round(sum(m["grid_kwh"] for m in metrics.values()), 2),
        "cost_jod": _round(sum(m["cost_jod"] for m in metrics.values()), 3),
        "co2_kg": _round(sum(m["co2_kg"] for m in metrics.values()), 2),
    }
    return {"totals": totals, "missing_dates": sorted(missing)}


def _load_json(path: Path) -> dict | list:
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def _fetch_solar(orders: list[dict], now: datetime, factory: dict) -> dict:
    """Fetch real forecasts for the dates that may contain jobs."""
    from solar import get_solar_curve  # Imported here so tests never call the network.

    deadlines = [_parse_datetime(order["deadline"]) for order in orders]
    last_date = max([now.date(), *[deadline.date() for deadline in deadlines]])
    solar_by_date = {}
    day = now.date()
    while day <= last_date:
        date_str = day.isoformat()
        solar_by_date[date_str] = list(
            get_solar_curve(
                date_str,
                peak_kw=float(factory["solar"]["peak_kw"]),
                loss_factor=float(factory["solar"]["loss_factor"]),
            )
        )
        day += timedelta(days=1)
    return solar_by_date


def main() -> None:
    parser = argparse.ArgumentParser(description="Build a SolarFlow production plan.")
    parser.add_argument("--strategy", choices=["solarflow", "baseline"], default="solarflow")
    parser.add_argument("--now", default=datetime.now().strftime("%Y-%m-%dT%H:%M"))
    parser.add_argument("--orders", type=Path, default=ORDERS_FILE)
    parser.add_argument("--factory", type=Path, default=FACTORY_FILE)
    parser.add_argument("--tariff", type=Path, default=TARIFF_FILE)
    args = parser.parse_args()

    now = _parse_datetime(args.now)
    orders = _load_json(args.orders)
    factory = _load_json(args.factory)
    tariff = tariff_for_class(_load_json(args.tariff), factory.get("tariff_class"))
    solar_by_date = _fetch_solar(orders, now, factory)
    plan = build_plan(orders, factory, solar_by_date, tariff, now, args.strategy)
    print(json.dumps(plan, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
