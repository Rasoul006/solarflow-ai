"""Deterministic production scheduler for SolarFlow AI.

The scheduler is pure Python: no LLM, no database, and no network calls inside
``build_plan``. It receives the orders, factory settings, solar curves, tariff,
and current time, then returns the Plan JSON described in ``PLAN.md``.

Two strategies are supported:

* ``solarflow`` prefers hours with more solar, then cheaper tariff periods.
* ``baseline`` fills the earliest available machine-hours and ignores solar and
  tariff preferences.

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


def _tariff_price_fils(tariff: dict, moment: datetime) -> int:
    """Return the tariff price in fils/kWh for the hour starting at moment."""
    minutes = moment.hour * 60
    for period in tariff.get("periods", []):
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
        normalised.append(
            {
                "id": order_id,
                "units": units,
                "deadline": _parse_datetime(order["deadline"]),
                "priority": int(order.get("priority", 2)),
            }
        )

    if order_policy == "priority":
        # Alternative: most important orders claim capacity first, even if a
        # less important order has an earlier deadline.
        return sorted(normalised, key=lambda item: (item["priority"], item["deadline"], item["id"]))
    # Earliest deadline first. Priority breaks ties; lower number is higher
    # priority. The id makes the result deterministic.
    return sorted(normalised, key=lambda item: (item["deadline"], item["priority"], item["id"]))


def _capacity_before(slots: list[dict], deadline: datetime) -> int:
    return sum(
        int(slot["machine"]["units_per_hour"])
        for slot in slots
        if slot["used_by"] is None and slot["end"] <= deadline
    )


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
) -> list[list[dict]]:
    """Return contiguous free blocks that could produce some of this order."""
    by_machine = defaultdict(list)
    for slot in slots:
        if slot["end"] <= deadline:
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


def _reserve_slots_for_order(
    order: dict,
    slots: list[dict],
    strategy: str,
    deadline: datetime,
) -> bool:
    """Reserve contiguous blocks for an order. Return False if capacity is short."""
    eligible = [
        slot for slot in slots if slot["used_by"] is None and slot["end"] <= deadline
    ]
    if sum(int(slot["machine"]["units_per_hour"]) for slot in eligible) < order["units"]:
        return False

    remaining = order["units"]
    while remaining > 0:
        load = _load_by_hour(slots)
        candidates = _candidate_blocks(remaining, slots, deadline)
        if not candidates:
            return False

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
        for slot in block:
            if remaining <= 0:
                break
            produced = min(uph, remaining)
            slot["used_by"] = order["id"]
            slot["units"] = produced
            remaining -= produced

    return True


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

    Every scheduled order gets an ``energy_class``: "A" on time on solar
    alone, "B" on time but needs grid power, "C" late. Infeasible orders
    are class C too.
    """
    if strategy not in ("solarflow", "baseline"):
        raise ValueError("strategy must be 'solarflow' or 'baseline'")
    if order_policy not in ("deadline", "priority"):
        raise ValueError("order_policy must be 'deadline' or 'priority'")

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
        }
    if order_policy == "priority":
        assumptions.append("orders are planned highest priority first, then by deadline")
    if allow_late:
        assumptions.append(
            "orders that cannot meet their deadline are scheduled as early as possible after it and marked late"
        )

    start = _ceil_hour(now)
    max_deadline = max(order["deadline"] for order in normalised_orders)
    # Extra days let us estimate an earliest finish for infeasible orders.
    horizon_end = max(max_deadline, start) + timedelta(days=30)
    slots = _build_slots(factory, solar_by_date, tariff, start, horizon_end, missing_dates)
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
        if _capacity_before(slots, order["deadline"]) < order["units"]:
            reason = (
                f"not enough machine-hours before deadline "
                f"{_format_datetime(order['deadline'])}"
            )
        elif not _reserve_slots_for_order(order, slots, strategy, order["deadline"]):
            reason = "planning failed to reserve enough machine-hours"
        else:
            scheduled_orders.append(order)
            continue

        # Late delivery. With the priority policy the late order claims the
        # earliest capacity at once, even if later orders slip. Otherwise it
        # waits until every other order is placed, so it does not make them
        # late too.
        if allow_late and order_policy == "priority":
            if _reserve_slots_for_order(order, slots, "baseline", horizon_end):
                scheduled_orders.append(order)
                continue
        infeasible_orders.append((order, reason))

    if allow_late and order_policy != "priority":
        still_infeasible = []
        for order, reason in infeasible_orders:
            if _reserve_slots_for_order(order, slots, "baseline", horizon_end):
                scheduled_orders.append(order)
            else:
                still_infeasible.append((order, reason))
        infeasible_orders = still_infeasible

    # Estimate infeasible finishes only after every feasible order has had a
    # chance to reserve capacity. The estimate marks slots as used, so it must
    # not run while later orders are still being scheduled.
    infeasible = []
    for order, reason in infeasible_orders:
        earliest = _earliest_finish(order, slots, start)
        infeasible.append(
            {
                "order_id": order["id"],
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
    }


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
    tariff = _load_json(args.tariff)
    solar_by_date = _fetch_solar(orders, now, factory)
    plan = build_plan(orders, factory, solar_by_date, tariff, now, args.strategy)
    print(json.dumps(plan, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
