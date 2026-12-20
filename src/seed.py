"""Seed the sample orders into the SolarFlow database.

``data/orders.json`` holds about one month of synthetic orders (20), in
three weekly batches. Each run of the prototype plans one batch, so 5-10
orders are active at a time, as in the proposal. Batch 1 (8 orders, dated
22-26 December 2026) is the default demo; without ``--start`` the deadlines
in ``data/orders.json`` are used as they are.

``--start`` shifts every deadline by the same whole number of days, keeping
their relative spacing, so the first deadline falls at least
``MIN_LEAD_HOURS`` after the start. ``--start now`` uses the real current
hour, matching the controller's clock.

Run from the project root::

    python src/seed.py --start now
    python src/seed.py --start now --batch 2
    python src/seed.py --start 2026-12-16T08:00 --batch all

Seeding twice is safe: existing order IDs are skipped, never duplicated.
"""

from __future__ import annotations

import argparse
import json
import math
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from database import get_db_path, get_order, init_db, save_order

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ORDERS_PATH = PROJECT_ROOT / "data" / "orders.json"

DEADLINE_FORMAT = "%Y-%m-%dT%H:%M"
# The first sample order needs a few working hours, so its shifted deadline
# must leave at least this much time after the start.
MIN_LEAD_HOURS = 10


def resolve_start(start: str | datetime) -> datetime:
    """Turn "now" or an ISO time into a datetime on the hour."""
    if isinstance(start, datetime):
        return start
    if str(start).strip().lower() == "now":
        return datetime.now().replace(minute=0, second=0, microsecond=0)
    return datetime.fromisoformat(str(start))


def load_orders(path: Path = ORDERS_PATH, batch: int | str = 1) -> list[dict[str, Any]]:
    """Read the sample orders of one batch (or ``"all"``) from JSON.

    An order without a ``batch`` field belongs to batch 1.
    """
    with open(path, encoding="utf-8") as handle:
        orders = json.load(handle)
    if not isinstance(orders, list):
        raise ValueError(f"{path} must contain a JSON list of orders")
    if str(batch).lower() == "all":
        return orders
    try:
        wanted = int(batch)
    except (TypeError, ValueError) as error:
        raise ValueError("batch must be a number or 'all'") from error
    selected = [order for order in orders if int(order.get("batch", 1)) == wanted]
    if not selected:
        raise ValueError(f"there is no batch {wanted} in {path}")
    return selected


def shift_orders(
    orders: list[dict[str, Any]], start: str | datetime
) -> tuple[list[dict[str, Any]], int]:
    """Shift all deadlines by whole days, keeping their spacing.

    Uses the smallest whole-day shift that puts the earliest deadline at
    least ``MIN_LEAD_HOURS`` after ``start`` (which may be "now"). Returns the
    shifted orders and the number of days applied; the shift can be negative.
    """
    if not orders:
        return [], 0

    start_at = resolve_start(start)
    earliest = min(
        datetime.fromisoformat(order["deadline"]) for order in orders
    )
    needed = start_at + timedelta(hours=MIN_LEAD_HOURS) - earliest
    days = math.ceil(needed.total_seconds() / 86400)
    delta = timedelta(days=days)

    shifted = []
    for order in orders:
        deadline = datetime.fromisoformat(order["deadline"]) + delta
        shifted.append({**order, "deadline": deadline.strftime(DEADLINE_FORMAT)})
    return shifted, days


def seed_orders(
    start: str | datetime | None = None,
    orders_path: Path = ORDERS_PATH,
    verbose: bool = True,
    batch: int | str = 1,
) -> dict[str, list[str]]:
    """Insert one batch of sample orders once; return what was inserted or skipped."""
    init_db()
    orders = load_orders(orders_path, batch)

    days = 0
    if start is not None:
        orders, days = shift_orders(orders, start)

    if verbose:
        if days:
            print(f"Shifted sample deadlines by {days:+d} day(s) to start on {start}.")
        print(f"Seeding {len(orders)} order(s) into {get_db_path()}")

    inserted: list[str] = []
    skipped: list[str] = []
    for order in orders:
        order_id = order["id"]
        if get_order(order_id) is not None:
            skipped.append(order_id)
            if verbose:
                print(f"SKIP     {order_id} (already exists)")
            continue

        save_order(
            order_id,
            order["units"],
            order["deadline"],
            order["priority"],
            name=order.get("name"),
        )
        inserted.append(order_id)
        if verbose:
            print(
                f"INSERTED {order.get('name', order_id)}  deadline={order['deadline']}  "
                f"units={order['units']}  priority={order['priority']}"
            )

    if verbose:
        print(f"Done: {len(inserted)} inserted, {len(skipped)} skipped.")
    return {"inserted": inserted, "skipped": skipped}


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed the SolarFlow sample orders.")
    parser.add_argument(
        "--start",
        help=(
            "now, or a start time such as 2026-12-16T08:00; deadlines shift by "
            "whole days so the first one is at least 10 hours later"
        ),
    )
    parser.add_argument(
        "--batch",
        default="1",
        help="which weekly batch of sample orders to seed: 1 (default), 2, 3, or all",
    )
    args = parser.parse_args()
    seed_orders(start=args.start, batch=args.batch)


if __name__ == "__main__":
    main()
