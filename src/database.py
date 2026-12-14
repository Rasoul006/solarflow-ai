"""SQLite storage for SolarFlow orders, plans, and events.

The database path is read from ``SOLARFLOW_DB`` every time a connection is
opened, so tests can point at a temporary file after importing this module.
The default is ``data/solarflow.db``.

Run the tests from the project root with::

    ./venv/bin/python src/test_database.py
"""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any

DEFAULT_DB_PATH = os.path.join("data", "solarflow.db")

ORDER_STATUSES = frozenset({"active", "planned", "done", "cancelled"})
PLAN_STATUSES = frozenset(
    {"pending_approval", "approved", "rejected", "scheduled", "running", "done", "failed", "replaced"}
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    id TEXT PRIMARY KEY,
    units INTEGER NOT NULL,
    deadline TEXT NOT NULL,
    priority INTEGER NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS plans (
    id TEXT PRIMARY KEY,
    plan_json TEXT NOT NULL,
    status TEXT NOT NULL,
    approval_id TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    detail TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chat_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    role TEXT NOT NULL,
    text TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS orders_status_idx ON orders (status);
CREATE INDEX IF NOT EXISTS chat_user_idx ON chat_messages (user_id, id);
CREATE INDEX IF NOT EXISTS events_kind_idx ON events (kind);
"""


def get_db_path() -> str:
    """Return the active database path, honouring ``SOLARFLOW_DB``."""
    return os.environ.get("SOLARFLOW_DB") or DEFAULT_DB_PATH


def _now() -> str:
    """Return a naive local timestamp in the project's ISO format."""
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def _connect() -> sqlite3.Connection:
    """Open a connection, creating the database directory when needed."""
    db_path = get_db_path()
    if db_path != ":memory:":
        Path(db_path).expanduser().parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def _row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def _check_order_status(status: str) -> None:
    if status not in ORDER_STATUSES:
        raise ValueError(
            f"unknown order status {status!r}; expected one of {sorted(ORDER_STATUSES)}"
        )


def _check_plan_status(status: str) -> None:
    if status not in PLAN_STATUSES:
        raise ValueError(
            f"unknown plan status {status!r}; expected one of {sorted(PLAN_STATUSES)}"
        )


def _log_event(conn: sqlite3.Connection, kind: str, detail: Any) -> None:
    if not isinstance(detail, str):
        detail = json.dumps(detail, ensure_ascii=False, sort_keys=True)
    conn.execute(
        "INSERT INTO events (kind, detail, created_at) VALUES (?, ?, ?)",
        (kind, detail, _now()),
    )


def init_db() -> None:
    """Create the database file and any missing tables."""
    with closing(_connect()) as conn:
        conn.executescript(SCHEMA)
        conn.commit()


def save_order(order_id: str, units: int, deadline: str, priority: int) -> None:
    """Insert a new active order.

    Orders are insert-only. A duplicate ID raises ``ValueError``; use
    :func:`update_order_status` to change an existing order's status.
    """
    units = int(units)
    priority = int(priority)
    if units <= 0:
        raise ValueError("order units must be a positive integer")
    if priority <= 0:
        raise ValueError("order priority must be a positive integer")
    try:
        datetime.fromisoformat(str(deadline))
    except ValueError as exc:
        raise ValueError(f"invalid order deadline {deadline!r}") from exc

    with closing(_connect()) as conn:
        try:
            conn.execute(
                """
                INSERT INTO orders (id, units, deadline, priority, status, created_at)
                VALUES (?, ?, ?, ?, 'active', ?)
                """,
                (order_id, units, deadline, priority, _now()),
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"order already exists: {order_id}") from exc
        _log_event(conn, "order_created", {"order_id": order_id, "units": units})
        conn.commit()


def get_order(order_id: str) -> dict[str, Any] | None:
    """Return one order as a dictionary, or ``None`` when it does not exist."""
    with closing(_connect()) as conn:
        row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        return _row_to_dict(row)


def get_orders(statuses: list[str]) -> list[dict[str, Any]]:
    """Return the orders with any of these statuses, earliest deadline first."""
    for status in statuses:
        _check_order_status(status)
    marks = ", ".join("?" for _ in statuses)
    with closing(_connect()) as conn:
        rows = conn.execute(
            f"SELECT * FROM orders WHERE status IN ({marks}) ORDER BY deadline, priority, id",
            tuple(statuses),
        ).fetchall()
        return [dict(row) for row in rows]


def get_active_orders() -> list[dict[str, Any]]:
    """Return every order whose status is ``active``, earliest deadline first."""
    with closing(_connect()) as conn:
        rows = conn.execute(
            """
            SELECT * FROM orders
            WHERE status = 'active'
            ORDER BY deadline, priority, id
            """
        ).fetchall()
        return [dict(row) for row in rows]


def update_order_status(order_id: str, status: str) -> None:
    """Explicitly change an order's status and record the change as an event."""
    _check_order_status(status)
    with closing(_connect()) as conn:
        row = conn.execute(
            "SELECT status FROM orders WHERE id = ?", (order_id,)
        ).fetchone()
        if row is None:
            raise ValueError(f"unknown order: {order_id}")

        previous = row["status"]
        conn.execute("UPDATE orders SET status = ? WHERE id = ?", (status, order_id))
        _log_event(
            conn,
            "order_status",
            {"order_id": order_id, "from": previous, "to": status},
        )
        conn.commit()


def update_order(
    order_id: str,
    units: int | None = None,
    deadline: str | None = None,
    priority: int | None = None,
    allow_planned: bool = False,
) -> dict[str, Any]:
    """Change an active order's units, deadline, or priority.

    Only ``active`` orders can change: a planned order is already queued in
    the factory, and a done or cancelled order is history. ``allow_planned``
    is used only by the approval flow, after the manager approved a
    replacement plan for that order. Every change is logged with its old and
    new values. Returns the updated order.
    """
    changes: dict[str, Any] = {}
    if units is not None:
        units = int(units)
        if units <= 0:
            raise ValueError("order units must be a positive integer")
        changes["units"] = units
    if deadline is not None:
        try:
            datetime.fromisoformat(str(deadline))
        except ValueError as exc:
            raise ValueError(f"invalid order deadline {deadline!r}") from exc
        changes["deadline"] = str(deadline)
    if priority is not None:
        priority = int(priority)
        if priority <= 0:
            raise ValueError("order priority must be a positive integer")
        changes["priority"] = priority
    if not changes:
        raise ValueError("nothing to change: give units, deadline, or priority")

    with closing(_connect()) as conn:
        row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if row is None:
            raise ValueError(f"unknown order: {order_id}")
        allowed = ("active", "planned") if allow_planned else ("active",)
        if row["status"] not in allowed:
            raise ValueError(
                f"order {order_id} is {row['status']}; only active orders can be changed"
            )

        assignments = ", ".join(f"{field} = ?" for field in changes)
        conn.execute(
            f"UPDATE orders SET {assignments} WHERE id = ?",
            (*changes.values(), order_id),
        )
        _log_event(
            conn,
            "order_updated",
            {
                "order_id": order_id,
                "from": {field: row[field] for field in changes},
                "to": changes,
            },
        )
        conn.commit()
        updated = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    return dict(updated)


def _new_plan_id() -> str:
    return f"PLAN-{uuid.uuid4().hex[:8]}"


def create_plan(plan: dict[str, Any], status: str = "pending_approval") -> str:
    """Store a plan as JSON and return its ``plan_id``.

    If the plan has no ``plan_id`` one is generated as ``PLAN-`` plus eight
    lowercase hex characters. A duplicate plan ID raises ``ValueError``.
    """
    if not isinstance(plan, dict):
        raise ValueError("plan must be a dictionary")
    _check_plan_status(status)

    stored = dict(plan)
    plan_id = stored.get("plan_id") or stored.get("id") or _new_plan_id()
    stored["plan_id"] = plan_id

    now = _now()
    with closing(_connect()) as conn:
        try:
            conn.execute(
                """
                INSERT INTO plans
                    (id, plan_json, status, approval_id, error, created_at, updated_at)
                VALUES (?, ?, ?, NULL, NULL, ?, ?)
                """,
                (plan_id, json.dumps(stored, ensure_ascii=False), status, now, now),
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"plan already exists: {plan_id}") from exc
        _log_event(conn, "plan_created", {"plan_id": plan_id})
        conn.commit()
    return plan_id


def get_plan(plan_id: str) -> dict[str, Any] | None:
    """Return a stored plan as a parsed dictionary, or ``None``."""
    with closing(_connect()) as conn:
        row = conn.execute(
            "SELECT plan_json FROM plans WHERE id = ?", (plan_id,)
        ).fetchone()
        return json.loads(row["plan_json"]) if row is not None else None


def get_plan_record(plan_id: str) -> dict[str, Any] | None:
    """Return a plan with its status, approval ID, and error, or ``None``.

    The result is ``{"plan_id", "status", "approval_id", "error", "plan"}``,
    where ``plan`` is the parsed Plan JSON.
    """
    with closing(_connect()) as conn:
        row = conn.execute(
            "SELECT id, plan_json, status, approval_id, error FROM plans WHERE id = ?",
            (plan_id,),
        ).fetchone()
    if row is None:
        return None
    return {
        "plan_id": row["id"],
        "status": row["status"],
        "approval_id": row["approval_id"],
        "error": row["error"],
        "plan": json.loads(row["plan_json"]),
    }


def list_plans(statuses: list[str] | None = None) -> list[dict[str, Any]]:
    """Plans as get_plan_record dictionaries, oldest first.

    ``statuses`` limits the list, for example ``["scheduled"]``.
    """
    query = "SELECT id, plan_json, status, approval_id, error, created_at, updated_at FROM plans"
    params: tuple = ()
    if statuses:
        for status in statuses:
            _check_plan_status(status)
        query += f" WHERE status IN ({', '.join('?' for _ in statuses)})"
        params = tuple(statuses)
    query += " ORDER BY created_at, rowid"
    with closing(_connect()) as conn:
        rows = conn.execute(query, params).fetchall()
    return [
        {
            "plan_id": row["id"],
            "status": row["status"],
            "approval_id": row["approval_id"],
            "error": row["error"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "plan": json.loads(row["plan_json"]),
        }
        for row in rows
    ]


def set_plan_status(
    plan_id: str,
    status: str,
    approval_id: str | None = None,
    error: str | None = None,
) -> None:
    """Change a plan's status, optionally recording its approval or error.

    ``approval_id`` and ``error`` are left unchanged when passed as ``None``,
    so a plan keeps its approval ID when it moves from ``approved`` to
    ``scheduled``.
    """
    _check_plan_status(status)
    with closing(_connect()) as conn:
        row = conn.execute(
            "SELECT status FROM plans WHERE id = ?", (plan_id,)
        ).fetchone()
        if row is None:
            raise ValueError(f"unknown plan: {plan_id}")

        previous = row["status"]
        conn.execute(
            """
            UPDATE plans
            SET status = ?,
                approval_id = COALESCE(?, approval_id),
                error = COALESCE(?, error),
                updated_at = ?
            WHERE id = ?
            """,
            (status, approval_id, error, _now(), plan_id),
        )
        _log_event(
            conn,
            "plan_status",
            {
                "plan_id": plan_id,
                "from": previous,
                "to": status,
                "approval_id": approval_id,
                "error": error,
            },
        )
        conn.commit()


def log_event(kind: str, detail: Any) -> None:
    """Append an event. Non-string details are stored as JSON."""
    if not kind:
        raise ValueError("event kind must not be empty")
    with closing(_connect()) as conn:
        _log_event(conn, kind, detail)
        conn.commit()


# --- Conversation memory -------------------------------------------------

CHAT_ROLES = ("user", "assistant")


def add_chat_message(user_id: int, role: str, text: str) -> None:
    """Remember one chat message (the manager's text or the agent's reply)."""
    if role not in CHAT_ROLES:
        raise ValueError(f"role must be one of {CHAT_ROLES}")
    with closing(_connect()) as conn:
        conn.executescript(SCHEMA)
        conn.execute(
            "INSERT INTO chat_messages (user_id, role, text, created_at) VALUES (?, ?, ?, ?)",
            (int(user_id), role, str(text), _now()),
        )
        conn.commit()


def get_chat_history(user_id: int, limit: int = 20, idle_hours: float = 2.0) -> list[dict[str, str]]:
    """The last ``limit`` messages of this user's conversation, oldest first.

    A conversation idle for ``idle_hours`` is over: nothing is returned, so
    the next message starts fresh.
    """
    with closing(_connect()) as conn:
        conn.executescript(SCHEMA)
        rows = conn.execute(
            "SELECT role, text, created_at FROM chat_messages WHERE user_id = ? "
            "ORDER BY id DESC LIMIT ?",
            (int(user_id), int(limit)),
        ).fetchall()
    if not rows:
        return []
    last = datetime.strptime(rows[0]["created_at"], "%Y-%m-%dT%H:%M:%S")
    if (datetime.now() - last).total_seconds() > idle_hours * 3600:
        return []
    return [{"role": row["role"], "text": row["text"]} for row in reversed(rows)]


def clear_chat_history(user_id: int) -> None:
    """Forget this user's conversation (the /new command)."""
    with closing(_connect()) as conn:
        conn.executescript(SCHEMA)
        conn.execute("DELETE FROM chat_messages WHERE user_id = ?", (int(user_id),))
        conn.commit()
