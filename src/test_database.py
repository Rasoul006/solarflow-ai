"""Tests for the SolarFlow database and seed script.

Run from the project root::

    ./venv/bin/python src/test_database.py

Every test uses a temporary database via ``SOLARFLOW_DB``. The real
``data/solarflow.db`` is never created or modified.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

import database
import seed

REAL_DB = Path("data/solarflow.db")
PLAN_ID_PATTERN = re.compile(r"^PLAN-[0-9a-f]{8}$")


def check(label: str, condition: bool, detail: object = "") -> None:
    if condition:
        print(f"PASS  {label}")
    else:
        raise AssertionError(f"FAIL  {label}  {detail}")


def query(db_path: Path, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute(sql, params).fetchall()


def table_names(db_path: Path) -> set[str]:
    rows = query(
        db_path,
        "SELECT name FROM sqlite_master "
        "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'",
    )
    return {row["name"] for row in rows}


def error_message(callable_) -> str:
    try:
        callable_()
    except ValueError as exc:
        return str(exc)
    return ""


def main() -> None:
    real_db_before = REAL_DB.stat().st_mtime_ns if REAL_DB.exists() else None
    previous_db_env = os.environ.get("SOLARFLOW_DB")

    try:
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "solarflow-test.db"
            os.environ["SOLARFLOW_DB"] = str(db_path)

            check(
                "SOLARFLOW_DB overrides the database path",
                Path(database.get_db_path()) == db_path,
                database.get_db_path(),
            )

            # --- Schema -------------------------------------------------
            database.init_db()
            database.init_db()  # must be safe to call twice
            check("init_db creates the database file", db_path.exists(), db_path)
            check(
                "all tables exist",
                table_names(db_path) == {"orders", "plans", "events", "chat_messages",
                                         "plan_drafts", "forecast_notices"},
                table_names(db_path),
            )

            # --- Conversation memory ------------------------------------
            check("a new user has no history", database.get_chat_history(7) == [])
            for i in range(25):
                database.add_chat_message(7, "user" if i % 2 == 0 else "assistant", f"m{i}")
            history = database.get_chat_history(7, limit=20)
            check("history keeps the last 20 messages, oldest first",
                  len(history) == 20 and history[0]["text"] == "m5" and history[-1]["text"] == "m24", history[:2])
            check("another user's history is separate", database.get_chat_history(8) == [])
            check("an idle conversation is over", database.get_chat_history(7, idle_hours=-1) == [])
            try:
                database.add_chat_message(7, "system", "x")
                check("an unknown role is rejected", False)
            except ValueError:
                check("an unknown role is rejected", True)
            database.clear_chat_history(7)
            check("/new clears the history", database.get_chat_history(7) == [])

            # --- Orders -------------------------------------------------
            database.save_order("ORD-A", 400, "2026-12-16T18:00", 2)
            order = database.get_order("ORD-A")
            check("save_order stores an order", order is not None)
            check("order ID round-trips", order["id"] == "ORD-A", order)
            check("order units round-trip", order["units"] == 400, order)
            check("order deadline round-trips", order["deadline"] == "2026-12-16T18:00", order)
            check("order priority round-trips", order["priority"] == 2, order)
            check("new orders are active", order["status"] == "active", order)
            check("unknown order returns None", database.get_order("NOPE") is None)

            message = error_message(
                lambda: database.save_order("ORD-A", 999, "2026-12-17T18:00", 1)
            )
            check("duplicate order ID raises ValueError", "already exists" in message, message)
            check(
                "a duplicate does not overwrite the original",
                database.get_order("ORD-A")["units"] == 400,
            )

            check(
                "units must be positive",
                database.get_order("ORD-B") is None
                and "positive" in error_message(
                    lambda: database.save_order("ORD-B", 0, "2026-12-17T18:00", 1)
                ),
            )
            check(
                "deadlines must parse",
                "deadline" in error_message(
                    lambda: database.save_order("ORD-B", 10, "not-a-date", 1)
                ),
            )

            database.save_order("ORD-B", 200, "2026-12-17T18:00", 1)
            database.save_order("ORD-C", 300, "2026-12-15T12:00", 3)

            active = database.get_active_orders()
            check(
                "get_active_orders returns active orders, earliest deadline first",
                [row["id"] for row in active] == ["ORD-C", "ORD-A", "ORD-B"],
                [row["id"] for row in active],
            )
            check("get_active_orders returns dictionaries", isinstance(active[0], dict))

            # --- Order status and events --------------------------------
            database.update_order_status("ORD-C", "done")
            check(
                "update_order_status changes the status",
                database.get_order("ORD-C")["status"] == "done",
            )
            check(
                "completed orders leave the active list",
                [row["id"] for row in database.get_active_orders()] == ["ORD-A", "ORD-B"],
            )
            check(
                "invalid order status is rejected",
                "unknown order status" in error_message(
                    lambda: database.update_order_status("ORD-A", "finished")
                ),
            )
            check(
                "updating an unknown order is rejected",
                "unknown order" in error_message(
                    lambda: database.update_order_status("NOPE", "done")
                ),
            )

            # --- Editing an order ----------------------------------------
            updated = database.update_order("ORD-B", units=250, priority=2)
            check(
                "update_order changes units and priority",
                updated["units"] == 250 and updated["priority"] == 2,
                updated,
            )
            check(
                "update_order keeps fields that were not given",
                updated["deadline"] == "2026-12-17T18:00" and updated["status"] == "active",
                updated,
            )
            database.update_order("ORD-B", deadline="2026-12-18T12:00")
            check(
                "update_order changes the deadline",
                database.get_order("ORD-B")["deadline"] == "2026-12-18T12:00",
            )
            check(
                "update_order needs at least one change",
                "nothing to change" in error_message(lambda: database.update_order("ORD-B")),
            )
            check(
                "update_order rejects bad units",
                "positive" in error_message(lambda: database.update_order("ORD-B", units=0)),
            )
            check(
                "update_order rejects a bad deadline",
                "deadline" in error_message(lambda: database.update_order("ORD-B", deadline="soon")),
            )
            check(
                "update_order rejects an unknown order",
                "unknown order" in error_message(lambda: database.update_order("NOPE", units=5)),
            )
            check(
                "update_order refuses orders that are not active",
                "only active" in error_message(lambda: database.update_order("ORD-C", units=5)),
            )
            edit_events = [
                json.loads(row["detail"])
                for row in query(
                    db_path,
                    "SELECT detail FROM events WHERE kind = 'order_updated' ORDER BY id",
                )
            ]
            check(
                "every edit is logged with old and new values",
                edit_events[0] == {
                    "order_id": "ORD-B",
                    "from": {"units": 200, "priority": 1},
                    "to": {"units": 250, "priority": 2},
                },
                edit_events,
            )

            order_events = query(
                db_path,
                "SELECT detail FROM events WHERE kind = 'order_status' ORDER BY id",
            )
            details = [json.loads(row["detail"]) for row in order_events]
            check(
                "order status changes are logged with old and new status",
                details
                and details[-1] == {"order_id": "ORD-C", "from": "active", "to": "done"},
                details,
            )

            # --- Plans --------------------------------------------------
            plan = {
                "jobs": [
                    {
                        "machine_id": "M1",
                        "order_id": "ORD-A",
                        "units": 200,
                        "start_at": "2026-12-16T10:00",
                        "end_at": "2026-12-16T14:00",
                    }
                ],
                "orders": [{"id": "ORD-A", "units": 400, "deadline": "2026-12-16T18:00"}],
                "totals": {"solar_kwh": 12.5, "grid_kwh": 27.5},
                "infeasible": [],
                "assumptions": ["solar allocation is proportional to load"],
            }
            plan_id = database.create_plan(plan)
            check("create_plan generates PLAN- plus 8 lowercase hex", bool(PLAN_ID_PATTERN.match(plan_id)), plan_id)
            stored_plan = database.get_plan(plan_id)
            check("stored plan round-trips", stored_plan["jobs"] == plan["jobs"], stored_plan)
            check("stored plan gains its plan_id", stored_plan["plan_id"] == plan_id, stored_plan)
            check("unknown plan returns None", database.get_plan("PLAN-00000000") is None)

            plan_row = query(db_path, "SELECT status, approval_id FROM plans WHERE id = ?", (plan_id,))[0]
            check("new plans are pending approval", plan_row["status"] == "pending_approval", dict(plan_row))
            check("new plans have no approval ID", plan_row["approval_id"] is None, dict(plan_row))

            fixed_id = "PLAN-deadbeef"
            check(
                "an explicit plan ID is kept",
                database.create_plan({"plan_id": fixed_id, "jobs": []}) == fixed_id,
            )
            check(
                "duplicate plan IDs raise ValueError",
                "already exists" in error_message(
                    lambda: database.create_plan({"plan_id": fixed_id, "jobs": []})
                ),
            )
            check(
                "invalid plan status is rejected",
                "unknown plan status" in error_message(lambda: database.create_plan({}, status="nope")),
            )

            # --- Plan status --------------------------------------------
            database.set_plan_status(plan_id, "approved", approval_id="APR-abc123")
            approved = query(
                db_path,
                "SELECT status, approval_id FROM plans WHERE id = ?",
                (plan_id,),
            )[0]
            check("set_plan_status approves a plan", approved["status"] == "approved", dict(approved))
            check("approval ID is stored", approved["approval_id"] == "APR-abc123", dict(approved))

            database.set_plan_status(plan_id, "scheduled")
            scheduled = query(
                db_path,
                "SELECT status, approval_id FROM plans WHERE id = ?",
                (plan_id,),
            )[0]
            check("plan status can move to scheduled", scheduled["status"] == "scheduled")
            check(
                "approval ID survives a status update without a new ID",
                scheduled["approval_id"] == "APR-abc123",
                dict(scheduled),
            )

            database.set_plan_status(plan_id, "failed", error="controller offline")
            failed = query(
                db_path,
                "SELECT status, approval_id, error FROM plans WHERE id = ?",
                (plan_id,),
            )[0]
            check("failures store a reason", failed["error"] == "controller offline", dict(failed))
            check("failures keep the approval ID", failed["approval_id"] == "APR-abc123", dict(failed))

            record = database.get_plan_record(plan_id)
            check(
                "get_plan_record returns status, approval, and error",
                record["status"] == "failed"
                and record["approval_id"] == "APR-abc123"
                and record["error"] == "controller offline",
                record,
            )
            check(
                "get_plan_record returns the parsed plan",
                record["plan"]["plan_id"] == plan_id,
                record,
            )
            check(
                "get_plan_record returns None for an unknown plan",
                database.get_plan_record("PLAN-ffffffff") is None,
            )
            listed = database.list_plans()
            check("list_plans returns every plan", plan_id in [item["plan_id"] for item in listed], listed)
            check(
                "list_plans filters by status",
                [item["plan_id"] for item in database.list_plans(["failed"])] == [plan_id]
                and database.list_plans(["scheduled"]) == [],
            )
            check(
                "list_plans rejects an unknown status",
                "unknown plan status" in error_message(lambda: database.list_plans(["finished"])),
            )
            check(
                "updating an unknown plan is rejected",
                "unknown plan" in error_message(
                    lambda: database.set_plan_status("PLAN-00000000", "done")
                ),
            )
            check(
                "invalid plan status updates are rejected",
                "unknown plan status" in error_message(
                    lambda: database.set_plan_status(plan_id, "cancelled")
                ),
            )

            plan_events = query(
                db_path, "SELECT detail FROM events WHERE kind = 'plan_status' ORDER BY id"
            )
            check(
                "plan status changes are logged",
                len(plan_events) == 3
                and json.loads(plan_events[0]["detail"])["to"] == "approved",
                [json.loads(row["detail"]) for row in plan_events],
            )

            # --- Generic events -----------------------------------------
            database.log_event("manual", {"note": "test", "value": 1})
            manual = query(db_path, "SELECT detail FROM events WHERE kind = 'manual'")[0]
            check(
                "log_event stores dictionary details as JSON",
                json.loads(manual["detail"]) == {"note": "test", "value": 1},
                manual["detail"],
            )

            # --- Seed date shifting -------------------------------------
            # The checks below are relative to the start so they keep holding
            # when the sample deadlines in data/orders.json move.
            samples = seed.load_orders()
            start = datetime.fromisoformat("2026-12-16T08:00")
            raw_earliest = min(datetime.fromisoformat(order["deadline"]) for order in samples)
            shifted, days = seed.shift_orders(samples, start)
            earliest = min(datetime.fromisoformat(order["deadline"]) for order in shifted)
            check(
                "seed shifts deadlines by whole days",
                (earliest - raw_earliest) % timedelta(days=1) == timedelta(0),
                days,
            )
            check(
                "the first deadline clears the 10-hour lead",
                earliest >= start + timedelta(hours=seed.MIN_LEAD_HOURS),
                earliest,
            )
            check(
                "the first deadline is less than a day beyond that lead",
                earliest < start + timedelta(hours=seed.MIN_LEAD_HOURS + 24),
                earliest,
            )
            check(
                "shifting preserves relative spacing",
                all(
                    datetime.fromisoformat(shifted[index]["deadline"])
                    - datetime.fromisoformat(shifted[index - 1]["deadline"])
                    == datetime.fromisoformat(samples[index]["deadline"])
                    - datetime.fromisoformat(samples[index - 1]["deadline"])
                    for index in range(1, len(samples))
                ),
            )
            check(
                "shifting keeps the deadline time of day",
                [order["deadline"][11:] for order in shifted]
                == [order["deadline"][11:] for order in samples],
            )
            late_start, late_days = seed.shift_orders(samples, "2026-12-16T15:00")
            late_earliest = min(datetime.fromisoformat(o["deadline"]) for o in late_start)
            check(
                "an afternoon start clears the lead after midnight",
                late_days == days + 1
                and late_earliest >= datetime.fromisoformat("2026-12-17T01:00"),
                (late_days, late_earliest),
            )
            now_shifted, _ = seed.shift_orders(samples, "now")
            earliest_now = datetime.fromisoformat(min(o["deadline"] for o in now_shifted))
            check(
                "seeding from now keeps the first deadline at least 10 hours ahead",
                earliest_now - datetime.now() >= timedelta(hours=seed.MIN_LEAD_HOURS - 1)
                and earliest_now - datetime.now() < timedelta(hours=seed.MIN_LEAD_HOURS + 24),
                earliest_now,
            )

            # --- Seeding twice ------------------------------------------
            first = seed.seed_orders(start="2026-12-16T08:00", verbose=False)
            check(
                "seed inserts all sample orders",
                len(first["inserted"]) == len(samples) and not first["skipped"],
                first,
            )
            second = seed.seed_orders(start="2026-12-16T08:00", verbose=False)
            check(
                "running seed again skips every order",
                not second["inserted"] and len(second["skipped"]) == len(samples),
                second,
            )
            sample_ids = [order["id"] for order in samples]
            placeholders = ",".join("?" for _ in sample_ids)
            count = query(
                db_path,
                f"SELECT COUNT(*) AS n FROM orders WHERE id IN ({placeholders})",
                tuple(sample_ids),
            )[0]["n"]
            check("seeding twice does not duplicate orders", count == len(samples), count)
            deadlines = query(
                db_path,
                f"SELECT deadline FROM orders WHERE id IN ({placeholders})",
                tuple(sample_ids),
            )
            check(
                "seeded orders in the database are on or after 16 December",
                all(row["deadline"] >= "2026-12-16T00:00" for row in deadlines),
                [row["deadline"] for row in deadlines],
            )

            # --- Sample batches -----------------------------------------
            every = seed.load_orders(batch="all")
            check("the sample file holds about a month of orders (20)", len(every) == 20, len(every))
            check(
                "each batch has 5 to 10 orders",
                all(5 <= len(seed.load_orders(batch=b)) <= 10 for b in (1, 2, 3)),
                [len(seed.load_orders(batch=b)) for b in (1, 2, 3)],
            )
            check("batch 1 is the default demo", [o["id"] for o in seed.load_orders()] == [o["id"] for o in samples])
            second_batch = seed.seed_orders(start="2026-12-23T08:00", verbose=False, batch=2)
            check(
                "batch 2 seeds its own orders",
                second_batch["inserted"] == [o["id"] for o in seed.load_orders(batch=2)],
                second_batch,
            )
            try:
                seed.load_orders(batch=9)
                check("an unknown batch is rejected", False)
            except ValueError:
                check("an unknown batch is rejected", True)

            # --- Isolation from the real database -----------------------
            check(
                "tests used the temporary database",
                Path(database.get_db_path()).resolve().parent == Path(temp_dir).resolve(),
            )
    finally:
        if previous_db_env is None:
            os.environ.pop("SOLARFLOW_DB", None)
        else:
            os.environ["SOLARFLOW_DB"] = previous_db_env

    real_db_after = REAL_DB.stat().st_mtime_ns if REAL_DB.exists() else None
    check(
        "the real data/solarflow.db was never created or modified",
        real_db_after == real_db_before,
        (real_db_before, real_db_after),
    )

    print("\nPASS")


if __name__ == "__main__":
    main()
