"""Deterministic tests for the SolarFlow scheduler.

Run from the project root:

    ./venv/bin/python src/test_scheduler.py

The tests use fixed data only. They never call Open-Meteo, the controller, the
database, or an LLM.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from scheduler import build_plan, evaluate_jobs

NOW = datetime(2026, 12, 7, 8, 0)

FACTORY = {
    "work_hours": {"start": 6, "end": 20},
    "solar": {"peak_kw": 80, "loss_factor": 0.8},
    "machines": [
        {"id": "M1", "power_kw": 10, "units_per_hour": 50},
        {"id": "M2", "power_kw": 15, "units_per_hour": 70},
    ],
}

FACTORY_ONE_MACHINE = {
    "work_hours": {"start": 6, "end": 20},
    "solar": {"peak_kw": 80, "loss_factor": 0.8},
    "machines": [{"id": "M1", "power_kw": 10, "units_per_hour": 50}],
}

TARIFF = {
    "currency": "JOD",
    "periods": [
        {"name": "off_peak", "start": "05:00", "end": "14:00", "price_fils": 59},
        {"name": "partial_peak", "start": "14:00", "end": "17:00", "price_fils": 69},
        {"name": "peak", "start": "17:00", "end": "23:00", "price_fils": 79},
        {"name": "partial_peak", "start": "23:00", "end": "05:00", "price_fils": 69},
    ],
    "emission_factor_kg_per_kwh": 0.4585,
}

ORDERS = [
    {
        "id": "ORD-1",
        "units": 100,
        "deadline": "2026-12-07T18:00",
        "priority": 1,
    },
    {
        "id": "ORD-2",
        "units": 50,
        "deadline": "2026-12-08T12:00",
        "priority": 2,
    },
]


def check(label: str, condition: bool, detail: object = "") -> None:
    if condition:
        print(f"PASS  {label}")
    else:
        raise AssertionError(f"FAIL  {label}  {detail}")


def solar_curve(date_str: str, midday_kw: float = 20.0) -> list[dict]:
    return [
        {
            "time": f"{date_str}T{hour:02d}:00",
            "solar_kw": midday_kw if 11 <= hour <= 15 else 0.0,
        }
        for hour in range(24)
    ]


def solar_map(*dates: str, midday_kw: float = 20.0) -> dict:
    return {date: solar_curve(date, midday_kw) for date in dates}


def parse(value: str) -> datetime:
    return datetime.fromisoformat(value)


def jobs_for(plan: dict, order_id: str) -> list[dict]:
    return [job for job in plan["jobs"] if job["order_id"] == order_id]


def scheduled_units(plan: dict, order_id: str) -> int:
    return sum(job["units"] for job in jobs_for(plan, order_id))


def check_no_overlap(plan: dict) -> None:
    by_machine: dict[str, list[tuple[datetime, datetime]]] = {}
    for job in plan["jobs"]:
        by_machine.setdefault(job["machine_id"], []).append(
            (parse(job["start_at"]), parse(job["end_at"]))
        )

    for machine_id, intervals in by_machine.items():
        intervals.sort()
        for index in range(1, len(intervals)):
            previous_end = intervals[index - 1][1]
            current_start = intervals[index][0]
            check(
                f"{machine_id} jobs do not overlap at {current_start}",
                current_start >= previous_end,
                f"previous ended {previous_end}",
            )


def check_job_bounds(plan: dict) -> None:
    for job in plan["jobs"]:
        start = parse(job["start_at"])
        end = parse(job["end_at"])
        check(
            f"{job['order_id']} on {job['machine_id']} starts inside work hours",
            start.hour >= 6,
            start,
        )
        check(
            f"{job['order_id']} on {job['machine_id']} ends by 20:00",
            end.hour <= 20 and (end.hour < 20 or end.minute == 0),
            end,
        )
        check(
            f"{job['order_id']} job has positive units",
            job["units"] > 0,
            job,
        )
        check(
            f"{job['order_id']} job end is after start",
            end > start,
            (start, end),
        )


def test_contract_and_solar_preference() -> None:
    plan = build_plan(
        ORDERS,
        FACTORY,
        solar_map("2026-12-07", "2026-12-08"),
        TARIFF,
        NOW,
        "solarflow",
    )

    check("plan contains the required keys", set(plan) == {
        "jobs", "orders", "totals", "infeasible", "assumptions", "engine"
    })
    check("jobs were produced", len(plan["jobs"]) > 0)
    check("ORD-1 is fully scheduled", scheduled_units(plan, "ORD-1") == 100)
    check("ORD-2 is fully scheduled", scheduled_units(plan, "ORD-2") == 50)
    check("no order is infeasible", plan["infeasible"] == [])
    check("both orders are on time", plan["totals"]["on_time"] == 2)
    check("no order is late", plan["totals"]["late"] == 0)

    check_no_overlap(plan)
    check_job_bounds(plan)

    for order in plan["orders"]:
        deadline = parse(order["deadline"])
        finish = parse(order["finish_at"])
        check(
            f"{order['id']} finishes by its deadline",
            finish <= deadline,
            (finish, deadline),
        )

    # With solar at 11:00-15:00, a solar-first plan should not start ORD-1 at
    # 08:00 when the deadline leaves room for midday.
    ord1_starts = [parse(job["start_at"]) for job in jobs_for(plan, "ORD-1")]
    check(
        "solarflow delays ORD-1 into the sunny window",
        all(start.hour >= 11 for start in ord1_starts),
        ord1_starts,
    )

    row_sum = round(sum(order["solar_kwh"] for order in plan["orders"]), 2)
    check(
        "total solar equals the order rows",
        abs(row_sum - plan["totals"]["solar_kwh"]) < 0.01,
        (row_sum, plan["totals"]["solar_kwh"]),
    )
    check(
        "solarflow uses some solar",
        plan["totals"]["solar_kwh"] > 0,
        plan["totals"],
    )


def test_baseline_starts_earliest() -> None:
    solar = solar_map("2026-12-07", "2026-12-08")
    solarflow = build_plan(ORDERS, FACTORY, solar, TARIFF, NOW, "solarflow")
    baseline = build_plan(ORDERS, FACTORY, solar, TARIFF, NOW, "baseline")

    check("baseline produces jobs", len(baseline["jobs"]) > 0)
    check_no_overlap(baseline)
    check_job_bounds(baseline)
    check("ORD-1 is fully scheduled in baseline", scheduled_units(baseline, "ORD-1") == 100)
    check("ORD-2 is fully scheduled in baseline", scheduled_units(baseline, "ORD-2") == 50)

    first_job = sorted(baseline["jobs"], key=lambda job: job["start_at"])[0]
    check(
        "baseline starts at the earliest work hour",
        first_job["start_at"] == "2026-12-07T08:00",
        first_job,
    )
    check(
        "baseline starts on the first machine",
        first_job["machine_id"] == "M1",
        first_job,
    )
    check(
        "baseline costs at least as much as solarflow",
        baseline["totals"]["cost_jod"] >= solarflow["totals"]["cost_jod"],
        (baseline["totals"], solarflow["totals"]),
    )
    check(
        "baseline uses less solar than solarflow",
        baseline["totals"]["solar_kwh"] < solarflow["totals"]["solar_kwh"],
        (baseline["totals"], solarflow["totals"]),
    )


def test_long_order_splits_across_days() -> None:
    order = {
        "id": "BIG",
        "units": 800,
        "deadline": "2026-12-08T18:00",
        "priority": 1,
    }
    plan = build_plan(
        [order],
        FACTORY_ONE_MACHINE,
        solar_map("2026-12-07", "2026-12-08"),
        TARIFF,
        NOW,
        "solarflow",
    )

    check("long order is fully scheduled", scheduled_units(plan, "BIG") == 800)
    check("long order has no infeasible entry", plan["infeasible"] == [])
    check("long order uses more than one job", len(jobs_for(plan, "BIG")) >= 2)

    dates = {job["start_at"][:10] for job in jobs_for(plan, "BIG")}
    check("long order spans at least two days", len(dates) >= 2, dates)
    check_no_overlap(plan)
    check_job_bounds(plan)
    check(
        "long order finishes by its deadline",
        parse(plan["orders"][0]["finish_at"]) <= parse(order["deadline"]),
        plan["orders"][0],
    )


def test_impossible_deadline() -> None:
    order = {
        "id": "TOO-LATE",
        "units": 500,
        "deadline": "2026-12-07T09:00",
        "priority": 1,
    }
    plan = build_plan(
        [order],
        FACTORY_ONE_MACHINE,
        solar_map("2026-12-07"),
        TARIFF,
        NOW,
        "solarflow",
    )

    check("impossible order is not scheduled", plan["orders"] == [])
    check("impossible order is listed", len(plan["infeasible"]) == 1)
    item = plan["infeasible"][0]
    check("infeasible entry names the order", item["order_id"] == "TOO-LATE", item)
    check(
        "infeasible entry explains the deadline",
        "deadline" in item["reason"],
        item,
    )
    check(
        "earliest finish is computed",
        item["earliest_finish"] == "2026-12-07T18:00",
        item,
    )
    check("no jobs are produced", plan["jobs"] == [])


def test_infeasible_order_does_not_block_other_orders() -> None:
    bad = {
        "id": "BAD",
        "units": 500,
        "deadline": "2026-12-07T09:00",
        "priority": 1,
    }
    good = {
        "id": "GOOD",
        "units": 100,
        "deadline": "2026-12-07T18:00",
        "priority": 2,
    }
    plan = build_plan(
        [bad, good],
        FACTORY_ONE_MACHINE,
        solar_map("2026-12-07"),
        TARIFF,
        NOW,
        "solarflow",
    )

    check("only the impossible order is infeasible", len(plan["infeasible"]) == 1)
    check("the impossible order is named", plan["infeasible"][0]["order_id"] == "BAD")
    check("the feasible order is still scheduled", scheduled_units(plan, "GOOD") == 100)
    check(
        "the feasible order finishes on time",
        parse(plan["orders"][0]["finish_at"]) <= parse(good["deadline"]),
        plan["orders"][0],
    )


def test_zero_solar_still_schedules() -> None:
    order = {
        "id": "NO-SUN",
        "units": 100,
        "deadline": "2026-12-07T18:00",
        "priority": 1,
    }
    plan = build_plan(
        [order],
        FACTORY_ONE_MACHINE,
        solar_map("2026-12-07", midday_kw=0.0),
        TARIFF,
        NOW,
        "solarflow",
    )

    check("zero-solar order is scheduled", scheduled_units(plan, "NO-SUN") == 100)
    check("zero-solar plan has no solar", plan["totals"]["solar_kwh"] == 0.0)
    check("zero-solar plan uses grid", plan["totals"]["grid_kwh"] > 0)
    check("zero-solar plan has a cost", plan["totals"]["cost_jod"] > 0)
    check("zero-solar plan has emissions", plan["totals"]["co2_kg"] > 0)


def test_missing_solar_is_declared() -> None:
    order = {
        "id": "NO-DATA",
        "units": 50,
        "deadline": "2026-12-07T18:00",
        "priority": 1,
    }
    plan = build_plan(
        [order],
        FACTORY_ONE_MACHINE,
        {},
        TARIFF,
        NOW,
        "solarflow",
    )

    check("missing-solar order is still scheduled", scheduled_units(plan, "NO-DATA") == 50)
    check(
        "missing solar date is named in assumptions",
        any("2026-12-07" in line and "missing" in line for line in plan["assumptions"]),
        plan["assumptions"],
    )


def test_empty_orders() -> None:
    plan = build_plan([], FACTORY, {}, TARIFF, NOW, "solarflow")

    check("empty plan has no jobs", plan["jobs"] == [])
    check("empty plan has no orders", plan["orders"] == [])
    check("empty plan has zero totals", all(
        value == 0 for value in plan["totals"].values()
    ))
    check("empty plan has no infeasible entries", plan["infeasible"] == [])
    check("empty plan still explains assumptions", len(plan["assumptions"]) > 0)


def test_busy_hours_are_kept_free() -> None:
    order = {
        "id": "SECOND",
        "units": 100,
        "deadline": "2026-12-07T18:00",
        "priority": 1,
    }
    busy = [
        {
            "machine_id": "M1",
            "order_id": "FIRST",
            "start_at": "2026-12-07T11:00",
            "end_at": "2026-12-07T14:00",
        }
    ]
    plan = build_plan(
        [order],
        FACTORY_ONE_MACHINE,
        solar_map("2026-12-07"),
        TARIFF,
        NOW,
        "solarflow",
        busy=busy,
    )

    check("order is scheduled around the queue", scheduled_units(plan, "SECOND") == 100, plan)
    busy_start = parse("2026-12-07T11:00")
    busy_end = parse("2026-12-07T14:00")
    check(
        "no job overlaps an already-queued job",
        all(
            parse(job["end_at"]) <= busy_start or parse(job["start_at"]) >= busy_end
            for job in plan["jobs"]
        ),
        plan["jobs"],
    )
    check(
        "busy hours are declared in assumptions",
        any("already queued" in line for line in plan["assumptions"]),
        plan["assumptions"],
    )

    whole_day = [
        {
            "machine_id": "M1",
            "order_id": "FIRST",
            "start_at": "2026-12-07T06:00",
            "end_at": "2026-12-07T20:00",
        }
    ]
    plan = build_plan(
        [order],
        FACTORY_ONE_MACHINE,
        solar_map("2026-12-07"),
        TARIFF,
        NOW,
        "solarflow",
        busy=whole_day,
    )
    check("a fully busy day makes the order infeasible", plan["jobs"] == [], plan["jobs"])
    check(
        "the infeasible order is reported",
        [item["order_id"] for item in plan["infeasible"]] == ["SECOND"],
        plan["infeasible"],
    )


def test_score_prefers_fewer_machine_hours() -> None:
    # SLOW is listed first and draws the same power for one fifth of the
    # output. Covering 50 units on it uses five sunny hours of solar; M1
    # needs one. Both are grid-free, so the planner must keep the extra
    # solar for other orders and pick M1.
    factory = {
        "work_hours": {"start": 6, "end": 20},
        "solar": {"peak_kw": 80, "loss_factor": 0.8},
        "machines": [
            {"id": "SLOW", "power_kw": 10, "units_per_hour": 10},
            {"id": "M1", "power_kw": 10, "units_per_hour": 50},
        ],
    }
    order = {"id": "SMALL", "units": 50, "deadline": "2026-12-07T18:00", "priority": 1}
    plan = build_plan([order], factory, solar_map("2026-12-07"), TARIFF, NOW, "solarflow")

    check("small order runs on the efficient machine", [job["machine_id"] for job in plan["jobs"]] == ["M1"], plan["jobs"])
    check("small order uses one machine-hour", plan["jobs"][0]["end_at"] == "2026-12-07T12:00", plan["jobs"])
    check("small order is grid-free", plan["totals"]["grid_kwh"] == 0.0, plan["totals"])


def test_score_counts_solar_already_used() -> None:
    # 10 kW of sun from 11:00 to 15:00 covers one 10 kW machine. Two orders
    # should not stack in the same sunny hour when another sunny hour is free.
    factory = {
        "work_hours": {"start": 6, "end": 20},
        "solar": {"peak_kw": 80, "loss_factor": 0.8},
        "machines": [
            {"id": "M1", "power_kw": 10, "units_per_hour": 50},
            {"id": "M2", "power_kw": 10, "units_per_hour": 50},
        ],
    }
    orders = [
        {"id": "A", "units": 50, "deadline": "2026-12-07T18:00", "priority": 1},
        {"id": "B", "units": 50, "deadline": "2026-12-07T18:00", "priority": 2},
    ]
    plan = build_plan(
        orders, factory, solar_map("2026-12-07", midday_kw=10.0), TARIFF, NOW, "solarflow"
    )
    starts = sorted(job["start_at"] for job in plan["jobs"])
    check("two small orders run in different sunny hours", len(set(starts)) == 2, plan["jobs"])
    check("both orders are grid-free", plan["totals"]["grid_kwh"] == 0.0, plan["totals"])


def test_energy_classes() -> None:
    # A small order fits entirely in sunny hours: class A.
    small = {"id": "SUNNY", "units": 50, "deadline": "2026-12-07T18:00", "priority": 1}
    plan = build_plan([small], FACTORY_ONE_MACHINE, solar_map("2026-12-07"), TARIFF, NOW, "solarflow")
    check("a solar-only order is class A", plan["orders"][0]["energy_class"] == "A", plan["orders"])
    check("class A is counted", plan["totals"]["class_a"] == 1, plan["totals"])

    # The same order with no sun needs grid power: class B.
    plan = build_plan(
        [small], FACTORY_ONE_MACHINE, solar_map("2026-12-07", midday_kw=0.0), TARIFF, NOW, "solarflow"
    )
    check("an on-time order that needs grid is class B", plan["orders"][0]["energy_class"] == "B", plan["orders"])
    check("class B is counted", plan["totals"]["class_b"] == 1, plan["totals"])

    # An impossible order is class C.
    impossible = {"id": "HUGE", "units": 5000, "deadline": "2026-12-07T12:00", "priority": 1}
    plan = build_plan([impossible], FACTORY_ONE_MACHINE, solar_map("2026-12-07"), TARIFF, NOW, "solarflow")
    check("an infeasible order counts as class C", plan["totals"]["class_c"] == 1, plan["totals"])
    check("an infeasible order is not scheduled by default", plan["jobs"] == [], plan["jobs"])


def test_allow_late_delivers_instead_of_dropping() -> None:
    impossible = {"id": "HUGE", "units": 600, "deadline": "2026-12-07T12:00", "priority": 1}
    plan = build_plan(
        [impossible], FACTORY_ONE_MACHINE, solar_map("2026-12-07", "2026-12-08"),
        TARIFF, NOW, "solarflow", allow_late=True,
    )
    row = plan["orders"][0]
    check("allow_late schedules every unit", scheduled_units(plan, "HUGE") == 600, plan["jobs"])
    check("allow_late leaves nothing infeasible", plan["infeasible"] == [], plan["infeasible"])
    check("a late order is marked late", row["status"] == "late" and plan["totals"]["late"] == 1, row)
    check("a late order is class C", row["energy_class"] == "C", row)
    check(
        "late hours are measured from the deadline",
        row["late_hours"] == int((parse(row["finish_at"]) - parse(row["deadline"])).total_seconds() // 3600)
        and row["late_hours"] > 0,
        row,
    )
    check(
        "a late order finishes as early as possible",
        row["finish_at"] == "2026-12-07T20:00",
        row,
    )
    check_no_overlap(plan)
    check_job_bounds(plan)


def test_deliver_late_protects_other_orders() -> None:
    # RUSH cannot fit before its deadline. Delivering it late must not push
    # NEXT (which fits on its own) past its deadline.
    orders = [
        {"id": "RUSH", "units": 900, "deadline": "2026-12-07T12:00", "priority": 1},
        {"id": "NEXT", "units": 300, "deadline": "2026-12-07T18:00", "priority": 2},
    ]
    solar = solar_map("2026-12-07", "2026-12-08", "2026-12-09")
    late_last = build_plan(orders, FACTORY_ONE_MACHINE, solar, TARIFF, NOW, "solarflow", allow_late=True)
    rows = {row["id"]: row for row in late_last["orders"]}
    check("deliver-late keeps the other order on time", rows["NEXT"]["status"] == "on_time", rows)
    check("deliver-late makes only the impossible order late", late_last["totals"]["late"] == 1, late_last["totals"])

    urgent_first = build_plan(
        orders, FACTORY_ONE_MACHINE, solar, TARIFF, NOW, "solarflow",
        order_policy="priority", allow_late=True,
    )
    rows = {row["id"]: row for row in urgent_first["orders"]}
    rush_late_last = next(row for row in late_last["orders"] if row["id"] == "RUSH")
    check("priority-first makes the other order late instead", rows["NEXT"]["status"] == "late", rows)
    check(
        "priority-first delivers the urgent order sooner",
        rows["RUSH"]["finish_at"] < rush_late_last["finish_at"],
        (rows["RUSH"], rush_late_last),
    )


def test_priority_first_policy() -> None:
    # One machine, 10 hours left today. URGENT (priority 1, later deadline)
    # and ROUTINE (priority 3, earlier deadline) cannot both finish today.
    orders = [
        {"id": "ROUTINE", "units": 300, "deadline": "2026-12-07T16:00", "priority": 3},
        {"id": "URGENT", "units": 300, "deadline": "2026-12-07T18:00", "priority": 1},
    ]
    solar = solar_map("2026-12-07", "2026-12-08")
    by_deadline = build_plan(orders, FACTORY_ONE_MACHINE, solar, TARIFF, NOW, "solarflow")
    by_priority = build_plan(orders, FACTORY_ONE_MACHINE, solar, TARIFF, NOW, "solarflow", order_policy="priority")
    check(
        "deadline policy drops the high-priority order",
        [item["order_id"] for item in by_deadline["infeasible"]] == ["URGENT"],
        by_deadline["infeasible"],
    )
    check(
        "priority policy keeps the high-priority order",
        [item["order_id"] for item in by_priority["infeasible"]] == ["ROUTINE"],
        by_priority["infeasible"],
    )
    check(
        "the priority policy is declared",
        any("highest priority first" in line for line in by_priority["assumptions"]),
        by_priority["assumptions"],
    )


def test_evaluate_jobs_rechecks_a_plan() -> None:
    plan = build_plan(ORDERS, FACTORY, solar_map("2026-12-07", "2026-12-08"), TARIFF, NOW, "solarflow")
    same = evaluate_jobs(plan["jobs"], FACTORY, solar_map("2026-12-07", "2026-12-08"), TARIFF)
    check(
        "the same forecast gives the same totals",
        all(same["totals"][key] == plan["totals"][key] for key in ("solar_kwh", "grid_kwh", "cost_jod", "co2_kg")),
        (same["totals"], plan["totals"]),
    )
    cloudy = evaluate_jobs(plan["jobs"], FACTORY, solar_map("2026-12-07", "2026-12-08", midday_kw=0.0), TARIFF)
    check("a sunless forecast removes the solar", cloudy["totals"]["solar_kwh"] == 0.0, cloudy)
    check("a sunless forecast raises the grid energy", cloudy["totals"]["grid_kwh"] > plan["totals"]["grid_kwh"], cloudy)


FACTORY_FOUR = {
    "work_hours": {"start": 6, "end": 20},
    "solar": {"peak_kw": 80, "loss_factor": 0.8},
    "machines": [
        {"id": "M1", "power_kw": 10, "units_per_hour": 50},
        {"id": "M2", "power_kw": 15, "units_per_hour": 70},
        {"id": "M3", "power_kw": 8, "units_per_hour": 40},
        {"id": "M4", "power_kw": 12, "units_per_hour": 60},
    ],
}

BUSY_ORDERS = [
    {"id": "ORD-1", "units": 400, "deadline": "2026-12-08T18:00", "priority": 2},
    {"id": "ORD-2", "units": 600, "deadline": "2026-12-09T12:00", "priority": 1},
    {"id": "ORD-3", "units": 1000, "deadline": "2026-12-09T18:00", "priority": 3},
    {"id": "ORD-4", "units": 300, "deadline": "2026-12-10T10:00", "priority": 2},
    {"id": "ORD-5", "units": 800, "deadline": "2026-12-10T17:00", "priority": 1},
]


def machines_per_order(plan: dict) -> dict[str, set]:
    used: dict[str, set] = {}
    for job in plan["jobs"]:
        used.setdefault(job["order_id"], set()).add(job["machine_id"])
    return used


def test_machine_limit_per_order() -> None:
    solar = solar_map("2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10")
    one = build_plan(BUSY_ORDERS, FACTORY_FOUR, solar, TARIFF, NOW, "solarflow", max_machines_per_order=1)
    two = build_plan(BUSY_ORDERS, FACTORY_FOUR, solar, TARIFF, NOW, "solarflow", max_machines_per_order=2)
    check("limit 1 keeps every order on one machine", all(len(m) == 1 for m in machines_per_order(one).values()), machines_per_order(one))
    check("limit 2 uses at most two machines per order", all(len(m) <= 2 for m in machines_per_order(two).values()), machines_per_order(two))
    for plan in (one, two):
        check_no_overlap(plan)
        check_job_bounds(plan)
        for order in BUSY_ORDERS:
            if order["id"] in {row["id"] for row in plan["orders"]}:
                check(f"{order['id']} gets all its units", scheduled_units(plan, order["id"]) == order["units"])
    check(
        "allowing a split is never more expensive",
        two["totals"]["cost_jod"] <= one["totals"]["cost_jod"] + 0.001,
        (two["totals"], one["totals"]),
    )
    try:
        build_plan(BUSY_ORDERS, FACTORY_FOUR, solar, TARIFF, NOW, "solarflow", max_machines_per_order=0)
        check("a machine limit below 1 is rejected", False)
    except ValueError:
        check("a machine limit below 1 is rejected", True)


def test_ortools_improves_the_greedy_plan() -> None:
    solar = solar_map("2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10")
    greedy = build_plan(BUSY_ORDERS, FACTORY_FOUR, solar, TARIFF, NOW, "solarflow", optimizer="greedy")
    best = build_plan(BUSY_ORDERS, FACTORY_FOUR, solar, TARIFF, NOW, "solarflow")
    again = build_plan(BUSY_ORDERS, FACTORY_FOUR, solar, TARIFF, NOW, "solarflow")
    check("the greedy plan says it is greedy", greedy["engine"] == "greedy", greedy["engine"])
    check("the default plan is optimised with OR-Tools", best["engine"] == "ortools-cp-sat", best["assumptions"])
    check(
        "OR-Tools is never more expensive than the greedy plan",
        best["totals"]["cost_jod"] <= greedy["totals"]["cost_jod"] + 0.001,
        (best["totals"], greedy["totals"]),
    )
    check("the optimised plan keeps every deadline", best["totals"]["late"] == 0 and not best["infeasible"], best["totals"])
    check("the optimised plan is repeatable", best["jobs"] == again["jobs"])
    check_no_overlap(best)
    check_job_bounds(best)
    for order in BUSY_ORDERS:
        check(f"optimised {order['id']} gets all its units", scheduled_units(best, order["id"]) == order["units"])
    baseline = build_plan(BUSY_ORDERS, FACTORY_FOUR, solar, TARIFF, NOW, "baseline")
    check("the baseline never uses the optimiser", baseline["engine"] == "greedy", baseline["engine"])


def test_tariff_classes() -> None:
    from scheduler import tariff_for_class, tariff_periods

    tariff = {
        "customer_class": "medium_industry",
        "classes": {
            "medium_industry": TARIFF["periods"],
            "large_industry": [dict(p, price_fils=p["price_fils"] + 51) for p in TARIFF["periods"]],
        },
        "emission_factor_kg_per_kwh": 0.4585,
    }
    check("the default class is used", tariff_periods(tariff) == TARIFF["periods"])
    large = tariff_for_class(tariff, "large_industry")
    check("a class can be selected", tariff_periods(large)[0]["price_fils"] == 110, tariff_periods(large))
    try:
        tariff_for_class(tariff, "household")
        check("an unknown class is rejected", False)
    except ValueError:
        check("an unknown class is rejected", True)
    solar = solar_map("2026-12-07", midday_kw=0.0)
    cheap = build_plan(ORDERS, FACTORY, solar, tariff, NOW, "solarflow")
    dear = build_plan(ORDERS, FACTORY, solar, large, NOW, "solarflow")
    check("the large-industry class costs more", dear["totals"]["cost_jod"] > cheap["totals"]["cost_jod"], (dear["totals"], cheap["totals"]))


def test_earliest_start_is_respected() -> None:
    solar = solar_map("2026-12-07", "2026-12-08")
    orders = [
        {"id": "A", "name": "Abu Mohammad", "units": 100, "deadline": "2026-12-08T18:00",
         "priority": 1, "earliest_start": "2026-12-08T09:00"},
        {"id": "B", "units": 300, "deadline": "2026-12-08T18:00", "priority": 2},
    ]
    for strategy in ("solarflow", "baseline"):
        plan = build_plan(orders, FACTORY, solar, TARIFF, NOW, strategy)
        starts = [job["start_at"] for job in plan["jobs"] if job["order_id"] == "A"]
        check(f"{strategy}: order A is planned", bool(starts), plan)
        check(f"{strategy}: A never starts before its earliest start",
              all(start >= "2026-12-08T09:00" for start in starts), starts)
        row = next(r for r in plan["orders"] if r["id"] == "A")
        check(f"{strategy}: the row keeps the order name", row["name"] == "Abu Mohammad", row)
        check(f"{strategy}: the row shows the earliest start",
              row.get("earliest_start") == "2026-12-08T09:00", row)


def test_earliest_start_too_late_is_infeasible() -> None:
    solar = solar_map("2026-12-07")
    orders = [{"id": "A", "units": 500, "deadline": "2026-12-07T19:00", "priority": 1,
               "earliest_start": "2026-12-07T17:00"}]
    plan = build_plan(orders, FACTORY_ONE_MACHINE, solar, TARIFF, NOW, "solarflow")
    check("an order that cannot fit after its earliest start is infeasible",
          plan["infeasible"] and "no earlier than" in plan["infeasible"][0]["reason"], plan)


def test_fixed_start_starts_exactly_then() -> None:
    solar = solar_map("2026-12-07", "2026-12-08")
    orders = [
        {"id": "A", "units": 150, "deadline": "2026-12-08T18:00", "priority": 2,
         "fixed_start": "2026-12-07T16:00"},
        {"id": "B", "units": 200, "deadline": "2026-12-08T18:00", "priority": 2},
    ]
    plan = build_plan(orders, FACTORY, solar, TARIFF, NOW, "solarflow")
    starts = sorted(job["start_at"] for job in plan["jobs"] if job["order_id"] == "A")
    check("the fixed-start order starts exactly at its fixed time",
          starts and starts[0] == "2026-12-07T16:00", plan["jobs"])
    row = next(r for r in plan["orders"] if r["id"] == "A")
    check("the row shows the fixed start", row.get("fixed_start") == "2026-12-07T16:00", row)


def test_machine_downtime_is_avoided() -> None:
    solar = solar_map("2026-12-07", "2026-12-08")
    downtime = [{"machine_id": "M2", "start_at": "2026-12-07T08:00", "end_at": None}]
    plan = build_plan(ORDERS, FACTORY, solar, TARIFF, NOW, "solarflow", downtime=downtime)
    check("nothing runs on a stopped machine",
          all(job["machine_id"] != "M2" for job in plan["jobs"]), plan["jobs"])
    check("the stop is noted in the assumptions",
          any("M2 stopped" in line for line in plan["assumptions"]), plan["assumptions"])
    window = [{"machine_id": "M1", "start_at": "2026-12-07T08:00", "end_at": "2026-12-07T20:00"}]
    plan = build_plan(ORDERS, FACTORY_ONE_MACHINE, solar, TARIFF, NOW, "solarflow", downtime=window)
    check("a machine back after its stop is used again",
          plan["jobs"] and all(job["start_at"] >= "2026-12-08T06:00" for job in plan["jobs"]),
          plan["jobs"])


def main() -> None:
    test_contract_and_solar_preference()
    test_baseline_starts_earliest()
    test_long_order_splits_across_days()
    test_impossible_deadline()
    test_infeasible_order_does_not_block_other_orders()
    test_zero_solar_still_schedules()
    test_missing_solar_is_declared()
    test_empty_orders()
    test_busy_hours_are_kept_free()
    test_score_prefers_fewer_machine_hours()
    test_score_counts_solar_already_used()
    test_energy_classes()
    test_allow_late_delivers_instead_of_dropping()
    test_deliver_late_protects_other_orders()
    test_priority_first_policy()
    test_evaluate_jobs_rechecks_a_plan()
    test_machine_limit_per_order()
    test_ortools_improves_the_greedy_plan()
    test_tariff_classes()
    test_earliest_start_is_respected()
    test_earliest_start_too_late_is_infeasible()
    test_fixed_start_starts_exactly_then()
    test_machine_downtime_is_avoided()
    print("\nAll scheduler tests passed.")


if __name__ == "__main__":
    main()
