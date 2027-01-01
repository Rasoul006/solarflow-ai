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
import re
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any

DEFAULT_DB_PATH = os.path.join("data", "solarflow.db")

ORDER_STATUSES = frozenset({"active", "planned", "done", "cancelled"})
# Order priorities: 1 = urgent, 2 = normal, 3 = low. Nothing else is accepted.
PRIORITIES = (1, 2, 3)
DRAFT_STATUSES = frozenset({"draft", "approved", "rejected", "superseded", "expired"})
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
    created_at TEXT NOT NULL,
    name TEXT,
    earliest_start TEXT,
    fixed_start TEXT,
    locked INTEGER NOT NULL DEFAULT 0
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
    created_at TEXT NOT NULL,
    alert INTEGER NOT NULL DEFAULT 0
);

-- Forecast-change replacements shown as a card but not yet approved. A
-- draft is not a plan: it gets a PLAN-ID only when the manager approves.
CREATE TABLE IF NOT EXISTS plan_drafts (
    id TEXT PRIMARY KEY,
    base_plan_id TEXT NOT NULL,
    plan_json TEXT NOT NULL,
    report_json TEXT NOT NULL,
    forecast_revision TEXT NOT NULL,
    status TEXT NOT NULL,
    plan_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- Forecast-change notices already sent (or skipped at startup), so one
-- change is reported once, also after a restart.
CREATE TABLE IF NOT EXISTS forecast_notices (
    key TEXT PRIMARY KEY,
    plan_id TEXT NOT NULL,
    events_key TEXT NOT NULL,
    new_solar_kwh REAL NOT NULL,
    sent INTEGER NOT NULL,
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


def check_priority(priority: Any) -> int:
    """Return a valid order priority (1, 2, or 3) or raise ``ValueError``."""
    if isinstance(priority, bool):
        raise ValueError("order priority must be 1, 2, or 3")
    try:
        value = int(priority)
    except (TypeError, ValueError) as exc:
        raise ValueError("order priority must be 1, 2, or 3") from exc
    if value != priority and not isinstance(priority, str):
        raise ValueError("order priority must be 1, 2, or 3")
    if value not in PRIORITIES:
        raise ValueError(
            f"order priority must be 1 (urgent), 2 (normal), or 3 (low), not {priority}"
        )
    return value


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


# Order columns added after the first release. ``init_db`` adds any that an
# older database file is missing, so existing data keeps working.
ORDER_EXTRA_COLUMNS = {
    "name": "TEXT",
    "earliest_start": "TEXT",
    "fixed_start": "TEXT",
    "locked": "INTEGER NOT NULL DEFAULT 0",
}
# Clearing a start constraint: pass this (or an empty string) to update_order.
CLEAR = "clear"


def init_db() -> None:
    """Create the database file and any missing tables and columns."""
    with closing(_connect()) as conn:
        conn.executescript(SCHEMA)
        have = {row["name"] for row in conn.execute("PRAGMA table_info(orders)")}
        for column, kind in ORDER_EXTRA_COLUMNS.items():
            if column not in have:
                conn.execute(f"ALTER TABLE orders ADD COLUMN {column} {kind}")
        _ready_chat(conn)
        conn.commit()


def _order_row(row: sqlite3.Row | None) -> dict[str, Any] | None:
    """An order as a dictionary; the name falls back to the internal ID."""
    if row is None:
        return None
    order = dict(row)
    order["name"] = order.get("name") or order["id"]
    order["locked"] = bool(order.get("locked"))
    return order


def _check_moment(value: Any, field: str) -> str:
    try:
        moment = datetime.fromisoformat(str(value))
    except ValueError as exc:
        raise ValueError(f"invalid order {field} {value!r}") from exc
    return moment.strftime("%Y-%m-%dT%H:%M")


def clean_name(name: Any) -> str:
    """A trimmed order name with single spaces, or ``ValueError``."""
    if not isinstance(name, str):
        raise ValueError("the order name must be text")
    cleaned = " ".join(name.split())
    if not cleaned:
        raise ValueError("the order name must not be empty")
    if len(cleaned) > 60:
        raise ValueError("the order name must be at most 60 characters")
    return cleaned


def name_key(name: str) -> str:
    """How names are compared: case, spaces, and Arabic letter forms ignored."""
    text = " ".join(str(name).casefold().split())
    for forms, plain in (("أإآٱ", "ا"), ("ى", "ي"), ("ة", "ه"), ("ؤ", "و"), ("ئ", "ي")):
        for form in forms:
            text = text.replace(form, plain)
    return "".join(ch for ch in text if ch not in "\u064b\u064c\u064d\u064e\u064f\u0650\u0651\u0652\u0640")


def next_order_id() -> str:
    """The next free internal order ID (ORD-<n>). The manager never sees it."""
    with closing(_connect()) as conn:
        rows = conn.execute("SELECT id FROM orders").fetchall()
    numbers = [0]
    for row in rows:
        match = re.fullmatch(r"ORD-(\d+)", str(row["id"]))
        if match:
            numbers.append(int(match.group(1)))
    return f"ORD-{max(numbers) + 1}"


def find_open_orders_by_name(name: str) -> list[dict[str, Any]]:
    """Open (active or planned) orders whose name matches ``name`` exactly."""
    key = name_key(name)
    return [order for order in get_orders(["active", "planned"]) if name_key(order["name"]) == key]


def order_names(order_ids: list[str] | None = None) -> dict[str, str]:
    """Map internal order IDs to the names the manager gave them."""
    with closing(_connect()) as conn:
        rows = conn.execute("SELECT id, name FROM orders").fetchall()
    names = {row["id"]: row["name"] or row["id"] for row in rows}
    if order_ids is None:
        return names
    return {order_id: names.get(order_id, order_id) for order_id in order_ids}


def set_order_locked(order_id: str, locked: bool) -> dict[str, Any]:
    """Lock or unlock an order. A locked planned order keeps its approved times."""
    with closing(_connect()) as conn:
        row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if row is None:
            raise ValueError(f"unknown order: {order_id}")
        conn.execute("UPDATE orders SET locked = ? WHERE id = ?", (1 if locked else 0, order_id))
        _log_event(conn, "order_locked" if locked else "order_unlocked", {"order_id": order_id})
        conn.commit()
        return _order_row(conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone())


def save_order(order_id: str, units: int, deadline: str, priority: int,
               name: str | None = None, earliest_start: str | None = None,
               fixed_start: str | None = None) -> None:
    """Insert a new active order.

    Orders are insert-only. A duplicate ID raises ``ValueError``; use
    :func:`update_order_status` to change an existing order's status.
    ``name`` is what the manager calls the order (defaults to the ID).
    ``earliest_start`` means "do not start before"; ``fixed_start`` means
    "start exactly then".
    """
    units = int(units)
    priority = check_priority(priority)
    if units <= 0:
        raise ValueError("order units must be a positive integer")
    deadline = _check_moment(deadline, "deadline")
    name = clean_name(name) if name is not None else order_id
    earliest = _check_moment(earliest_start, "earliest start") if earliest_start else None
    fixed = _check_moment(fixed_start, "fixed start") if fixed_start else None
    _check_window(deadline, earliest, fixed)

    with closing(_connect()) as conn:
        try:
            conn.execute(
                """
                INSERT INTO orders (id, units, deadline, priority, status, created_at,
                                    name, earliest_start, fixed_start, locked)
                VALUES (?, ?, ?, ?, 'active', ?, ?, ?, ?, 0)
                """,
                (order_id, units, deadline, priority, _now(), name, earliest, fixed),
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"order already exists: {order_id}") from exc
        _log_event(conn, "order_created", {"order_id": order_id, "units": units, "name": name})
        conn.commit()


def _check_window(deadline: str, earliest: str | None, fixed: str | None) -> None:
    if earliest and earliest >= deadline:
        raise ValueError("the earliest start must be before the deadline")
    if fixed and fixed >= deadline:
        raise ValueError("the fixed start must be before the deadline")


def get_order(order_id: str) -> dict[str, Any] | None:
    """Return one order as a dictionary, or ``None`` when it does not exist."""
    with closing(_connect()) as conn:
        row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        return _order_row(row)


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
        return [_order_row(row) for row in rows]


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
        return [_order_row(row) for row in rows]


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
    name: str | None = None,
    earliest_start: str | None = None,
    fixed_start: str | None = None,
) -> dict[str, Any]:
    """Change an active order's units, deadline, priority, or start window.

    Only ``active`` orders can change: a planned order is already queued in
    the factory, and a done or cancelled order is history. ``allow_planned``
    is used only by the approval flow, after the manager approved a
    replacement plan for that order. A name alone may change on any open
    order, because it changes nothing in the factory. ``earliest_start`` or
    ``fixed_start`` set to :data:`CLEAR` (or "") removes that constraint.
    Every change is logged with its old and new values. Returns the order.
    """
    changes: dict[str, Any] = {}
    if units is not None:
        units = int(units)
        if units <= 0:
            raise ValueError("order units must be a positive integer")
        changes["units"] = units
    if deadline is not None:
        changes["deadline"] = _check_moment(deadline, "deadline")
    if priority is not None:
        changes["priority"] = check_priority(priority)
    for field, value in (("earliest_start", earliest_start), ("fixed_start", fixed_start)):
        if value is None:
            continue
        changes[field] = None if value in ("", CLEAR) else _check_moment(value, field.replace("_", " "))
    if name is not None:
        changes["name"] = clean_name(name)
    if not changes:
        raise ValueError("nothing to change: give units, deadline, priority, name, or a start time")

    with closing(_connect()) as conn:
        row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if row is None:
            raise ValueError(f"unknown order: {order_id}")
        only_name = set(changes) == {"name"}
        allowed = ("active", "planned") if (allow_planned or only_name) else ("active",)
        if row["status"] not in allowed:
            raise ValueError(
                f"order {order_id} is {row['status']}; only active orders can be changed"
            )
        merged = {**dict(row), **changes}
        _check_window(merged["deadline"], merged.get("earliest_start"), merged.get("fixed_start"))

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
    return _order_row(updated)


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


def withdrawn_jobs() -> dict[str, list[dict[str, Any]]]:
    """The jobs withdrawn from each replaced plan, by plan ID."""
    with closing(_connect()) as conn:
        rows = conn.execute("SELECT detail FROM events WHERE kind = 'plan_jobs_withdrawn'").fetchall()
    details = [json.loads(row["detail"]) for row in rows]
    return {detail["plan_id"]: detail["jobs"] for detail in details}


# --- Conversation memory -------------------------------------------------

CHAT_ROLES = ("user", "assistant")


def _ready_chat(conn: sqlite3.Connection) -> None:
    """Create the chat table, or add the column an older file is missing."""
    conn.executescript(SCHEMA)
    if "alert" not in {row["name"] for row in conn.execute("PRAGMA table_info(chat_messages)")}:
        conn.execute("ALTER TABLE chat_messages ADD COLUMN alert INTEGER NOT NULL DEFAULT 0")


def add_chat_message(user_id: int, role: str, text: str, alert: bool = False) -> None:
    """Remember one chat message (the manager's text or the agent's reply).

    ``alert`` marks a message the bot sent by itself, so that a burst of them
    cannot push the real conversation out of memory.
    """
    if role not in CHAT_ROLES:
        raise ValueError(f"role must be one of {CHAT_ROLES}")
    with closing(_connect()) as conn:
        _ready_chat(conn)
        conn.execute(
            "INSERT INTO chat_messages (user_id, role, text, created_at, alert) VALUES (?, ?, ?, ?, ?)",
            (int(user_id), role, str(text), _now(), int(alert)),
        )
        conn.commit()


def get_chat_history(user_id: int, limit: int = 20, idle_hours: float = 2.0,
                     alerts: int = 5) -> list[dict[str, str]]:
    """The last ``limit`` messages of this user's conversation, oldest first.

    The latest ``alerts`` automatic alerts come on top of that limit, in
    their place in the conversation. A conversation idle for ``idle_hours`` is over: nothing is returned, so
    the next message starts fresh.
    """
    with closing(_connect()) as conn:
        _ready_chat(conn)
        rows = conn.execute(
            "SELECT id, role, text, created_at FROM ("
            "SELECT * FROM (SELECT * FROM chat_messages WHERE user_id = ? AND alert = 0 "
            "ORDER BY id DESC LIMIT ?) UNION ALL "
            "SELECT * FROM (SELECT * FROM chat_messages WHERE user_id = ? AND alert = 1 "
            "ORDER BY id DESC LIMIT ?)) ORDER BY id DESC",
            (int(user_id), int(limit), int(user_id), int(alerts)),
        ).fetchall()
    if not rows:
        return []
    last = datetime.strptime(rows[0]["created_at"], "%Y-%m-%dT%H:%M:%S")
    if (datetime.now() - last).total_seconds() > idle_hours * 3600:
        return []
    return [{"role": row["role"], "text": row["text"]} for row in reversed(rows)]


def last_message_is_alert(user_id: int) -> bool:
    """True when the newest message in the chat is one the bot sent by itself."""
    with closing(_connect()) as conn:
        _ready_chat(conn)
        row = conn.execute(
            "SELECT alert FROM chat_messages WHERE user_id = ? ORDER BY id DESC LIMIT 1", (int(user_id),)
        ).fetchone()
    return bool(row and row["alert"])


def clear_chat_history(user_id: int) -> None:
    """Forget this user's conversation (the /new command)."""
    with closing(_connect()) as conn:
        _ready_chat(conn)
        conn.execute("DELETE FROM chat_messages WHERE user_id = ?", (int(user_id),))
        conn.commit()


def latest_approved_plan() -> dict[str, Any] | None:
    """The most recently approved plan that is still queued, or ``None``.

    A plan's ``updated_at`` is set when it becomes ``scheduled`` (approved
    and queued) and does not change while it stays queued, so the newest
    ``updated_at`` is the latest approval. Older approved plans are ignored.
    """
    plans = list_plans(["scheduled", "running"])
    if not plans:
        return None
    return max(plans, key=lambda item: (item["updated_at"], item["created_at"]))


# --- Forecast-change drafts and notices ------------------------------------


def _new_draft_id() -> str:
    return f"DRAFT-{uuid.uuid4().hex[:8]}"


def create_draft(base_plan_id: str, plan: dict[str, Any], report: dict[str, Any],
                 forecast_revision: str) -> str:
    """Store a replacement draft for an approved plan and return its ID.

    Older open drafts for the same approved plan are marked superseded, so
    only the newest one can be approved.
    """
    draft_id = _new_draft_id()
    now = _now()
    with closing(_connect()) as conn:
        conn.executescript(SCHEMA)
        conn.execute(
            "UPDATE plan_drafts SET status = 'superseded', updated_at = ? "
            "WHERE base_plan_id = ? AND status = 'draft'",
            (now, base_plan_id),
        )
        conn.execute(
            """
            INSERT INTO plan_drafts
                (id, base_plan_id, plan_json, report_json, forecast_revision,
                 status, plan_id, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, 'draft', NULL, ?, ?)
            """,
            (draft_id, base_plan_id, json.dumps(plan, ensure_ascii=False),
             json.dumps(report, ensure_ascii=False), str(forecast_revision), now, now),
        )
        _log_event(conn, "draft_created", {"draft_id": draft_id, "base_plan_id": base_plan_id})
        conn.commit()
    return draft_id


def _draft_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "draft_id": row["id"],
        "base_plan_id": row["base_plan_id"],
        "plan": json.loads(row["plan_json"]),
        "report": json.loads(row["report_json"]),
        "forecast_revision": row["forecast_revision"],
        "status": row["status"],
        "plan_id": row["plan_id"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def get_draft(draft_id: str) -> dict[str, Any] | None:
    with closing(_connect()) as conn:
        conn.executescript(SCHEMA)
        row = conn.execute("SELECT * FROM plan_drafts WHERE id = ?", (draft_id,)).fetchone()
    return _draft_row(row) if row is not None else None


def latest_draft(base_plan_id: str | None = None) -> dict[str, Any] | None:
    """The newest open draft (for one approved plan, if given)."""
    query = "SELECT * FROM plan_drafts WHERE status = 'draft'"
    params: tuple = ()
    if base_plan_id is not None:
        query += " AND base_plan_id = ?"
        params = (base_plan_id,)
    query += " ORDER BY created_at DESC, rowid DESC LIMIT 1"
    with closing(_connect()) as conn:
        conn.executescript(SCHEMA)
        row = conn.execute(query, params).fetchone()
    return _draft_row(row) if row is not None else None


def set_draft_status(draft_id: str, status: str) -> None:
    if status not in DRAFT_STATUSES:
        raise ValueError(f"unknown draft status {status!r}")
    with closing(_connect()) as conn:
        conn.executescript(SCHEMA)
        conn.execute(
            "UPDATE plan_drafts SET status = ?, updated_at = ? WHERE id = ?",
            (status, _now(), draft_id),
        )
        _log_event(conn, "draft_status", {"draft_id": draft_id, "to": status})
        conn.commit()


def promote_draft(draft_id: str, plan_id: str) -> None:
    """Atomically turn an open draft into a pending_approval plan.

    The plan record is created and the draft marked approved in one
    transaction; if the draft is no longer open, nothing is written.
    """
    now = _now()
    with closing(_connect()) as conn:
        conn.executescript(SCHEMA)
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT plan_json, status FROM plan_drafts WHERE id = ?", (draft_id,)
            ).fetchone()
            if row is None:
                raise ValueError(f"unknown draft: {draft_id}")
            if row["status"] != "draft":
                raise ValueError(f"draft {draft_id} is already {row['status']}")
            plan = json.loads(row["plan_json"])
            plan["plan_id"] = plan_id
            conn.execute(
                """
                INSERT INTO plans
                    (id, plan_json, status, approval_id, error, created_at, updated_at)
                VALUES (?, ?, 'pending_approval', NULL, NULL, ?, ?)
                """,
                (plan_id, json.dumps(plan, ensure_ascii=False), now, now),
            )
            conn.execute(
                "UPDATE plan_drafts SET status = 'approved', plan_id = ?, updated_at = ? WHERE id = ?",
                (plan_id, now, draft_id),
            )
            _log_event(conn, "plan_created", {"plan_id": plan_id, "from_draft": draft_id})
            conn.commit()
        except Exception:
            conn.rollback()
            raise


def notice_seen(key: str) -> bool:
    with closing(_connect()) as conn:
        conn.executescript(SCHEMA)
        row = conn.execute("SELECT 1 FROM forecast_notices WHERE key = ?", (key,)).fetchone()
    return row is not None


def last_notice(plan_id: str) -> dict[str, Any] | None:
    """The newest recorded notice for one approved plan."""
    with closing(_connect()) as conn:
        conn.executescript(SCHEMA)
        row = conn.execute(
            "SELECT * FROM forecast_notices WHERE plan_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (plan_id,),
        ).fetchone()
    return dict(row) if row is not None else None


def record_notice(key: str, plan_id: str, events_key: str, new_solar_kwh: float,
                  sent: bool = True) -> bool:
    """Remember a forecast-change notice. Returns False if it was known."""
    with closing(_connect()) as conn:
        conn.executescript(SCHEMA)
        try:
            conn.execute(
                "INSERT INTO forecast_notices (key, plan_id, events_key, new_solar_kwh, sent, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (key, plan_id, events_key, float(new_solar_kwh), 1 if sent else 0, _now()),
            )
        except sqlite3.IntegrityError:
            return False
        conn.commit()
    return True
