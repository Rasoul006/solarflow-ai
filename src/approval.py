"""Human approval flow shared by the Telegram bot and the terminal chat.

The agent only proposes plans. This module runs the manager's decision:
it checks that the plan is still valid, creates an approval ID only after
the manager says yes, registers it with the controller using
``MANAGER_KEY``, and sends the exact stored plan to ``POST /schedule``.
Any failure marks the plan failed and says that nothing was started.
"""

from __future__ import annotations

import os
import re
import sys
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import requests

SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import database

DEFAULT_FACTORY_URL = "http://127.0.0.1:5000"
HTTP_TIMEOUT = 10.0
MESSAGE_LIMIT = 4000  # Telegram allows 4096 characters per message.
MAX_CARD_LINES = 8
SIMULATION_LABEL = "Simulation: synthetic factory, real solar forecast and tariff."

# Shown in the bot's welcome message and the terminal help, so both explain
# priorities the same way the scheduler uses them.
PRIORITY_GUIDE = (
    "Order priorities (only 1, 2, or 3; a lower number is more important):\n"
    "• 1 = urgent\n"
    "• 2 = normal\n"
    "• 3 = low, can wait\n"
    "Plans follow deadlines first. Priority decides who goes first when two "
    "orders share a deadline, and, if an order cannot make its deadline, the "
    "\"priority first\" option lets priority 1 orders take capacity before the others."
)

# One decision at a time, so a double click cannot approve a plan twice.
# Re-entrant: approving a draft creates its plan and then approves it.
DECISION_LOCK = threading.RLock()


def factory_url() -> str:
    return os.getenv("FACTORY_URL", DEFAULT_FACTORY_URL).rstrip("/")


def is_manager(user_id: int) -> bool:
    """True when MANAGER_USER_ID is unset or matches the Telegram user."""
    allowed = os.getenv("MANAGER_USER_ID", "").strip()
    return not allowed or str(user_id) == allowed


def short(text: str) -> str:
    return text if len(text) <= MESSAGE_LIMIT else text[: MESSAGE_LIMIT - 1] + "…"


def plain_text(text: str) -> str:
    """Strip Markdown that Telegram or a terminal would show as raw symbols.

    The agent is asked for plain text, but a model can still slip in
    ``**bold**`` or ``# headings``. This is a display safety net only.
    """
    text = text.replace("**", "").replace("__", "")
    text = re.sub(r"^\s{0,3}#{1,6}\s+", "", text, flags=re.MULTILINE)
    return text


def hm(value: str) -> str:
    """2026-12-16T10:00 -> 12-16 10:00 for compact cards."""
    return value[5:].replace("T", " ") if isinstance(value, str) else str(value)


def order_label(order_id: str, plan: dict | None = None) -> str:
    """The manager's name for an order (never the internal ID if a name exists)."""
    for row in (plan or {}).get("orders", []):
        if row.get("id") == order_id and row.get("name"):
            return str(row["name"])
    for job in (plan or {}).get("jobs", []):
        if job.get("order_id") == order_id and job.get("order_name"):
            return str(job["order_name"])
    for change in plan_changes(plan or {}):
        if change.get("order_id") == order_id and change.get("name"):
            return str(change["name"])
    try:
        return database.order_names([order_id]).get(order_id, order_id)
    except Exception:
        return order_id


def plan_changes(plan: dict) -> list[dict]:
    """Every order change a replacement plan applies after approval.

    New plans carry ``order_changes`` (a list). Older stored plans carry the
    single ``order_change``; both shapes stay readable.
    """
    changes = plan.get("order_changes")
    if changes:
        return changes
    change = plan.get("order_change")
    return [change] if change else []


def format_plan_card(plan_id: str, plan: dict, title: str | None = None) -> str:
    """A short approval card. Every number is copied from the stored plan."""
    totals = plan.get("totals", {})
    jobs = plan.get("jobs", [])
    orders = plan.get("orders", [])
    machines = sorted({job["machine_id"] for job in jobs})

    lines = [title or f"📋 Plan {plan_id}"]
    if plan.get("option_description") and not plan_changes(plan):
        lines.append(f"🔀 {plan['option_description']}")
    if plan.get("replaces_plan_id"):
        lines.append(
            f"♻️ Replaces the jobs of {plan['replaces_plan_id']} that have not started."
        )
    changes = plan_changes(plan)
    cancels = [change["order_id"] for change in changes if change["action"] == "cancel"]
    if cancels:
        noun = "order" if len(cancels) == 1 else "orders"
        lines.append(
            f"🗑 Cancels {noun} {', '.join(order_label(c, plan) for c in cancels)} after approval."
        )
    for change in changes:
        if change["action"] == "cancel":
            continue
        moved = ", ".join(
            f"{k} {change['before'][k]} → {change['after'][k]}"
            for k in ("units", "deadline", "priority")
            if change["before"][k] != change["after"][k]
        )
        lines.append(f"✏️ Changes order {order_label(change['order_id'], plan)} after approval: {moved}")
    if plan.get("shift"):
        lines.append(f"🕔 Shift: {plan['shift']}")
    lines += [
        f"Orders: {len(orders)} | Jobs: {len(jobs)} | Machines: {', '.join(machines) or '-'}",
        f"☀️ Solar: {totals.get('solar_kwh', 0)} kWh | 🔌 Grid: {totals.get('grid_kwh', 0)} kWh",
        f"💰 Cost: {totals.get('cost_jod', 0)} JOD | 🌍 CO₂: {totals.get('co2_kg', 0)} kg",
        f"⏱ On time: {totals.get('on_time', 0)} | Late: {totals.get('late', 0)}",
    ]
    if "class_a" in totals:
        lines.append(
            f"🏷 A solar only: {totals['class_a']} | B needs grid: {totals['class_b']} "
            f"| C late/cannot meet: {totals['class_c']}"
        )
    saved = plan.get("comparison", {}).get("saved")
    percent = plan.get("comparison", {}).get("saved_percent", {})
    if saved:
        lines.append(
            f"📉 vs baseline: saves {saved['cost_jod']} JOD ({percent.get('cost_jod', 0)}%), "
            f"{saved['co2_kg']} kg CO₂, {saved['grid_kwh']} kWh grid"
        )

    if orders:
        lines.append("")
        for order in orders[:MAX_CARD_LINES]:
            tag = f" [{order['energy_class']}]" if order.get("energy_class") else ""
            late = f" ⚠️ LATE by {order['late_hours']} h" if order.get("late_hours") else ""
            lines.append(
                f"• {order_label(order['id'], plan)}{tag}: {order['units']} units, done {hm(order['finish_at'])} "
                f"(deadline {hm(order['deadline'])}){late}"
            )
        if len(orders) > MAX_CARD_LINES:
            lines.append(f"• … and {len(orders) - MAX_CARD_LINES} more")

    if plan.get("solar_warning"):
        lines.append("")
        lines.append(f"⚠️ {plan['solar_warning']}")

    if plan.get("weather_note"):
        lines.append("")
        lines.append(f"🌦 {plan['weather_note']}")

    infeasible = plan.get("infeasible", [])
    if infeasible:
        lines.append("")
        lines.append("⚠️ Cannot meet deadline (not in this plan):")
        for item in infeasible[:MAX_CARD_LINES]:
            lines.append(f"• {item.get('name') or order_label(item['order_id'], plan)}: {item['reason']}")

    risks = plan_risks(plan)
    if risks:
        lines.append("")
        lines.append("Risks:")
        lines.extend(f"• {risk}" for risk in risks)

    lines.append("")
    lines.append(SIMULATION_LABEL)
    return short("\n".join(lines))


def format_draft_card(draft: dict) -> str:
    """The card for a forecast-change draft. It has no plan ID yet."""
    return format_plan_card(
        draft["draft_id"],
        draft["plan"],
        title=(
            f"📋 Proposed replacement (draft {draft['draft_id']}): no plan is "
            "pending until you press Approve"
        ),
    )


def plan_risks(plan: dict) -> list[str]:
    """Plain risks of a plan for the approval card (proposal step 6)."""
    risks = []
    late = [row for row in plan.get("orders", []) if row.get("status") == "late"]
    if late:
        risks.append(
            f"{len(late)} order(s) would be delivered late; the customer's deadline "
            "is not changed and the customer must be told."
        )
    if plan.get("infeasible"):
        risks.append(f"{len(plan['infeasible'])} order(s) are left out of this plan.")
    if plan.get("shift"):
        risks.append("Needs staff for the extended shift.")
    totals = plan.get("totals", {})
    energy = float(totals.get("solar_kwh", 0)) + float(totals.get("grid_kwh", 0))
    if energy and float(totals.get("grid_kwh", 0)) / energy >= 0.5:
        risks.append("Most energy comes from the grid; cost depends on the tariff.")
    risks.append("Cloudier weather than forecast lowers solar and raises grid use.")
    return risks


def _controller_error(response: Any) -> str:
    try:
        body = response.json()
    except ValueError:
        body = {}
    message = body.get("error") if isinstance(body, dict) else None
    return f"HTTP {response.status_code}: {message or 'no details'}"


def _fail(plan_id: str, reason: str) -> str:
    database.set_plan_status(plan_id, "failed", error=reason)
    database.log_event("approval_failed", {"plan_id": plan_id, "reason": reason})
    return f"⚠️ Plan {plan_id} was NOT scheduled.\nReason: {reason}\nNothing was started."


def _event_keys(events: list, first_day: str, last_day: str) -> set[tuple]:
    """The weather events that touch the plan's days, comparable as tuples."""
    keys = set()
    for event in events or []:
        try:
            start, end = str(event["start"])[:16], str(event["end"])[:16]
            if start[:10] <= last_day and end > f"{first_day}T00:00":
                keys.add((str(event["id"]), start, end, round(float(event["percent"]), 1)))
        except (KeyError, TypeError, ValueError):
            continue
    return keys


def weather_changed(plan: dict, http: Any = requests, base: str | None = None) -> bool:
    """True if the weather events on the plan's days differ from when it was made.

    A plan built before a weather update would be approved with out-of-date
    solar. An unreadable controller does not block the approval here; the
    approval call itself will fail then.
    """
    days = sorted({job["start_at"][:10] for job in plan.get("jobs", [])})
    if not days:
        return False
    try:
        response = http.get(f"{base or factory_url()}/weather/events", timeout=HTTP_TIMEOUT)
        if getattr(response, "status_code", 200) != 200:
            return False
        current = response.json().get("events", [])
    except Exception:
        return False
    return _event_keys(current, days[0], days[-1]) != _event_keys(
        plan.get("weather_events", []), days[0], days[-1]
    )


def changed_orders(plan: dict) -> list[str]:
    """Orders in the plan that were edited, cancelled, or planned since.

    A plan is only valid for the orders exactly as they were when it was
    made. Approving it after an edit would run old quantities or deadlines.
    """
    changed = []
    replacing = bool(plan.get("replaces_plan_id"))
    changes = plan_changes(plan)
    changed_ids = set()
    # Every order this replacement changes must still be exactly as it was.
    for change in changes:
        changed_ids.add(change["order_id"])
        current = database.get_order(change["order_id"])
        before = change["before"]
        if (
            current is None
            or current["status"] != "planned"
            or int(current["units"]) != int(before["units"])
            or int(current["priority"]) != int(before["priority"])
            or datetime.fromisoformat(current["deadline"])
            != datetime.fromisoformat(before["deadline"])
        ):
            changed.append(change["order_id"])
    for order in plan.get("orders", []):
        if order["id"] in changed_ids:
            continue  # Checked above; its deadline in the plan is the new one.
        current = database.get_order(order["id"])
        if replacing:
            # A replacement plan re-times orders that are already planned;
            # its units are what is still left to make.
            if (
                current is None
                or current["status"] != "planned"
                or datetime.fromisoformat(current["deadline"])
                != datetime.fromisoformat(order["deadline"])
            ):
                changed.append(order["id"])
            continue
        if (
            current is None
            or current["status"] != "active"
            or int(current["units"]) != int(order["units"])
            or datetime.fromisoformat(current["deadline"])
            != datetime.fromisoformat(order["deadline"])
        ):
            changed.append(order["id"])
    return changed


def approve_plan(plan_id: str, http: Any = requests) -> str:
    """Run the approval contract for one plan and return the manager message.

    1. The plan must exist and still be pending_approval.
    2. Create an approval ID now, after the manager's click.
    3. POST /approve/<id> with X-Manager-Key and the plan ID.
    4. POST /schedule with the approval ID and the exact stored plan.
    5. Only then mark the plan scheduled and its orders planned.

    Any failure marks the plan failed and says that nothing was started.
    """
    with DECISION_LOCK:
        record = database.get_plan_record(plan_id)
        if record is None:
            return f"⚠️ Plan {plan_id} was not found. Nothing was started."
        if record["status"] != "pending_approval":
            return f"ℹ️ Plan {plan_id} is already {record['status']}. Nothing new was started."

        plan = record["plan"]
        replaces = plan.get("replaces_plan_id")
        if replaces:
            old = database.get_plan_record(replaces)
            if old is None or old["status"] not in ("scheduled", "running"):
                return _fail(
                    plan_id,
                    f"plan {replaces} is no longer queued, so it cannot be replaced; "
                    "ask for a new plan",
                )
        stale = changed_orders(plan)
        if stale:
            return _fail(
                plan_id,
                f"order(s) {', '.join(order_label(o, plan) for o in stale)} changed after this plan was made; "
                "ask for a new plan",
            )

        key = os.getenv("MANAGER_KEY", "").strip()
        if not key:
            return _fail(plan_id, "MANAGER_KEY is not set, so approvals cannot be sent")

        base = factory_url()
        if weather_changed(plan, http, base):
            return _fail(
                plan_id,
                "the weather changed after this plan was made; ask for a new plan",
            )
        approval_id = f"APR-{uuid.uuid4().hex[:12]}"

        try:
            response = http.post(
                f"{base}/approve/{approval_id}",
                json={"plan_id": plan_id},
                headers={"X-Manager-Key": key},
                timeout=HTTP_TIMEOUT,
            )
        except requests.exceptions.RequestException as error:
            return _fail(plan_id, f"factory controller unreachable ({type(error).__name__})")
        if response.status_code != 200:
            return _fail(plan_id, f"controller refused the approval ({_controller_error(response)})")

        database.set_plan_status(plan_id, "approved", approval_id=approval_id)

        try:
            response = http.post(
                f"{base}/schedule",
                json={"approval_id": approval_id, "plan": plan},
                timeout=HTTP_TIMEOUT,
            )
        except requests.exceptions.RequestException as error:
            return _fail(plan_id, f"factory controller unreachable ({type(error).__name__})")
        if response.status_code != 200:
            return _fail(plan_id, f"controller rejected the plan ({_controller_error(response)})")

        try:
            body = response.json()
        except ValueError:
            body = {}
        clock = body.get("clock", "unknown") if isinstance(body, dict) else "unknown"

        database.set_plan_status(plan_id, "scheduled")
        if replaces:
            database.set_plan_status(replaces, "replaced")
        for change in plan_changes(plan):
            # Applied only now, after the manager approved the replacement.
            if change["action"] == "cancel":
                database.update_order_status(change["order_id"], "cancelled")
            else:
                fields = {
                    k: change["after"].get(k)
                    for k in ("units", "deadline", "priority", "earliest_start", "fixed_start")
                    if change["after"].get(k) != change["before"].get(k)
                }
                for k in ("earliest_start", "fixed_start"):
                    if k in fields and not fields[k]:
                        fields[k] = database.CLEAR
                if fields:
                    database.update_order(change["order_id"], allow_planned=True, **fields)
        for order in plan.get("orders", []):
            try:
                database.update_order_status(order["id"], "planned")
            except ValueError:
                pass  # The order is not in the DB; the plan is still queued.

    jobs = plan.get("jobs", [])
    lines = [
        f"✅ Plan {plan_id} approved and queued by the factory controller.",
        f"Approval: {approval_id} | Controller clock: {hm(clock)}",
    ]
    if replaces:
        cancelled = body.get("cancelled_jobs", 0) if isinstance(body, dict) else 0
        lines.append(f"♻️ {cancelled} unstarted job(s) of {replaces} were withdrawn.")
    changes = plan_changes(plan)
    cancelled_ids = [change["order_id"] for change in changes if change["action"] == "cancel"]
    updated_ids = [change["order_id"] for change in changes if change["action"] != "cancel"]
    for order_id in cancelled_ids:
        lines.append(f"📝 Order {order_label(order_id, plan)} cancelled.")
    for order_id in updated_ids:
        lines.append(f"📝 Order {order_label(order_id, plan)} updated.")
    lines.append(f"{len(jobs)} job(s) queued:")
    for job in jobs[:MAX_CARD_LINES]:
        lines.append(
            f"• {job['machine_id']} {order_label(job['order_id'], plan)} {job['units']}u "
            f"{hm(job['start_at'])}–{job['end_at'][11:]}"
        )
    if len(jobs) > MAX_CARD_LINES:
        lines.append(f"• … and {len(jobs) - MAX_CARD_LINES} more")
    lines.append("Machines start at their queued times as the simulated clock advances.")
    return short("\n".join(lines))


def reject_plan(plan_id: str) -> str:
    """Mark a pending plan rejected. The controller is never called."""
    with DECISION_LOCK:
        record = database.get_plan_record(plan_id)
        if record is None:
            return f"⚠️ Plan {plan_id} was not found. Nothing was started."
        if record["status"] != "pending_approval":
            return f"ℹ️ Plan {plan_id} is already {record['status']}. Nothing changed."
        database.set_plan_status(plan_id, "rejected")
    return f"❌ Plan {plan_id} rejected. No machines were started."


def record_reject_reason(plan_id: str, code: str, text: str | None = None) -> None:
    """Keep why the manager rejected a plan (for the report and later questions)."""
    database.log_event(
        "plan_rejection_reason",
        {"plan_id": plan_id, "reason": code, "text": (text or "").strip()[:300]},
    )


def _draft_revision(draft: dict) -> str:
    """The forecast revision now, on the draft's dates (the real check)."""
    import forecast_watch  # Imported here: it pulls in the agent module.

    return forecast_watch.current_revision(draft["report"]["forecast_dates"])


def approve_draft(draft_id: str, http: Any = requests, revision: Any = None) -> str:
    """Approve a forecast-change draft: only now does it become a plan.

    1. The draft must still be open.
    2. It is validated against the latest forecast: a new forecast revision
       since the card was made expires it.
    3. The pending plan record is created atomically from the draft.
    4. The usual approval flow queues the exact stored plan, which withdraws
       the old plan's unstarted jobs. Jobs that already started finish.

    ``revision(draft)`` returns the current forecast revision; tests inject it.
    """
    with DECISION_LOCK:
        draft = database.get_draft(draft_id)
        if draft is None:
            return f"⚠️ Draft {draft_id} was not found. Nothing was started."
        if draft["status"] != "draft":
            return f"ℹ️ Draft {draft_id} is already {draft['status']}. Nothing new was started."
        try:
            current = (revision or _draft_revision)(draft)
        except Exception as error:
            return (
                f"⚠️ The latest forecast could not be checked ({type(error).__name__}), so "
                f"draft {draft_id} was not approved. Nothing was started; try again."
            )
        if current != draft["forecast_revision"]:
            database.set_draft_status(draft_id, "expired")
            return (
                f"⚠️ The solar forecast changed after draft {draft_id} was made, so it was "
                "not approved. Nothing was started. Ask me to propose it again."
            )
        plan_id = f"PLAN-{uuid.uuid4().hex[:8]}"
        try:
            database.promote_draft(draft_id, plan_id)
        except ValueError as error:
            return f"⚠️ {error}. Nothing was started."
        return approve_plan(plan_id, http=http)


def reject_draft(draft_id: str) -> str:
    """Discard a draft. The factory and the approved plan stay unchanged."""
    with DECISION_LOCK:
        draft = database.get_draft(draft_id)
        if draft is None:
            return f"⚠️ Draft {draft_id} was not found. Nothing changed."
        if draft["status"] != "draft":
            return f"ℹ️ Draft {draft_id} is already {draft['status']}. Nothing changed."
        database.set_draft_status(draft_id, "rejected")
    return (
        f"❌ Draft {draft_id} discarded. Nothing changed in the factory; "
        f"approved plan {draft['base_plan_id']} stays."
    )
