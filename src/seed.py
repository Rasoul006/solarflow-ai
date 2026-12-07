"""Seed the sample orders into the SolarFlow database.

The sample orders in ``data/orders.json`` end on 9 December. The competition
quick check is on 16-17 December, so ``--start`` shifts every deadline by the
same whole number of days, keeping their relative spacing.

Run from the project root::

    ./venv/bin/python src/seed.py --start 2026-12-16T08:00

Seeding twice is safe: existing order IDs are skipped, never duplicated.
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from database import get_db_path, get_order, init_db, save_order

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ORDERS_PATH = PROJECT_ROOT / "data" / "orders.json"

DEADLINE_FORMAT = "%Y-%m-%dT%H:%M"


def load_orders(path: Path = ORDERS_PATH) -> list[dict[str, Any]]:
    """Read the sample orders from JSON."""
    with open(path, encoding="utf-8") as handle:
        orders = json.load(handle)
    if not isinstance(orders, list):
        raise ValueError(f"{path} must contain a JSON list of orders")
    return orders


def shift_orders(
    orders: list[dict[str, Any]], start: str | datetime
) -> tuple[list[dict[str, Any]], int]:
    """Shift all deadlines by whole days so the earliest lands on ``start``.

    Returns the shifted orders and the number of days applied. A start earlier
    than the first sample deadline shifts backwards by the same rule.
    """
    if not orders:
        return [], 0

    start_date = (
        start.date() if isinstance(start, datetime) else datetime.fromisoformat(str(start)).date()
    )
    earliest = min(
        datetime.fromisoformat(order["deadline"]) for order in orders
    )
    days = (start_date - earliest.date()).days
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
) -> dict[str, list[str]]:
    """Insert the sample orders once and return what was inserted or skipped."""
    init_db()
    orders = load_orders(orders_path)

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
        )
        inserted.append(order_id)
        if verbose:
            print(
                f"INSERTED {order_id}  deadline={order['deadline']}  "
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
            "Shift all deadlines by whole days so the earliest lands on this "
            "date, for example 2026-12-16T08:00"
        ),
    )
    args = parser.parse_args()
    seed_orders(start=args.start)


if __name__ == "__main__":
    main()
