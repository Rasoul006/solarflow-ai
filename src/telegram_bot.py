"""Telegram UI and human approval flow for SolarFlow AI.

The manager writes in plain language. The real agent (``agent.ask_agent``)
answers and may propose a plan. The bot shows the plan's Python-computed
numbers with Approve and Reject buttons.

Only when the manager presses Approve does the bot create an approval ID,
register it with the controller using ``MANAGER_KEY``, and send the exact
stored plan to ``POST /schedule``. The agent never sees the key and has no
tool that approves or schedules.

There is no fallback agent. If the real agent cannot be imported, the bot
fails at startup instead of inventing a plan.

Run from the project root (needs a real ``.env``)::

    python src/telegram_bot.py
"""

from __future__ import annotations

import asyncio
import os
import re
import sys
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import database
from agent import ask_agent  # No fallback: a missing agent must fail loudly.

load_dotenv()

DEFAULT_FACTORY_URL = "http://127.0.0.1:5000"
HTTP_TIMEOUT = 10.0
TELEGRAM_LIMIT = 4000  # Telegram allows 4096 characters per message.
MAX_CARD_LINES = 8
SIMULATION_LABEL = "Simulation: synthetic factory, real solar forecast and tariff."

# One decision at a time, so a double click cannot approve a plan twice.
DECISION_LOCK = threading.Lock()


def factory_url() -> str:
    return os.getenv("FACTORY_URL", DEFAULT_FACTORY_URL).rstrip("/")


def is_manager(user_id: int) -> bool:
    """True when MANAGER_USER_ID is unset or matches the Telegram user."""
    allowed = os.getenv("MANAGER_USER_ID", "").strip()
    return not allowed or str(user_id) == allowed


def _short(text: str) -> str:
    return text if len(text) <= TELEGRAM_LIMIT else text[: TELEGRAM_LIMIT - 1] + "…"


def plain_text(text: str) -> str:
    """Strip Markdown that Telegram would show as raw symbols.

    The agent is asked for plain text, but a model can still slip in
    ``**bold**`` or ``# headings``. This is a display safety net only.
    """
    text = text.replace("**", "").replace("__", "")
    text = re.sub(r"^\s{0,3}#{1,6}\s+", "", text, flags=re.MULTILINE)
    return text


def _hm(value: str) -> str:
    """2026-12-16T10:00 -> 12-16 10:00 for compact cards."""
    return value[5:].replace("T", " ") if isinstance(value, str) else str(value)


def format_plan_card(plan_id: str, plan: dict) -> str:
    """A short approval card. Every number is copied from the stored plan."""
    totals = plan.get("totals", {})
    jobs = plan.get("jobs", [])
    orders = plan.get("orders", [])
    machines = sorted({job["machine_id"] for job in jobs})

    lines = [
        f"📋 Plan {plan_id}",
        f"Orders: {len(orders)} | Jobs: {len(jobs)} | Machines: {', '.join(machines) or '-'}",
        f"☀️ Solar: {totals.get('solar_kwh', 0)} kWh | 🔌 Grid: {totals.get('grid_kwh', 0)} kWh",
        f"💰 Cost: {totals.get('cost_jod', 0)} JOD | 🌍 CO₂: {totals.get('co2_kg', 0)} kg",
        f"⏱ On time: {totals.get('on_time', 0)} | Late: {totals.get('late', 0)}",
    ]

    if orders:
        lines.append("")
        for order in orders[:MAX_CARD_LINES]:
            lines.append(
                f"• {order['id']}: {order['units']} units, done {_hm(order['finish_at'])} "
                f"(deadline {_hm(order['deadline'])})"
            )
        if len(orders) > MAX_CARD_LINES:
            lines.append(f"• … and {len(orders) - MAX_CARD_LINES} more")

    if plan.get("solar_warning"):
        lines.append("")
        lines.append(f"⚠️ {plan['solar_warning']}")

    infeasible = plan.get("infeasible", [])
    if infeasible:
        lines.append("")
        lines.append("⚠️ Cannot meet deadline (not in this plan):")
        for item in infeasible[:MAX_CARD_LINES]:
            lines.append(f"• {item['order_id']}: {item['reason']}")

    lines.append("")
    lines.append(SIMULATION_LABEL)
    return _short("\n".join(lines))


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


def changed_orders(plan: dict) -> list[str]:
    """Orders in the plan that were edited, cancelled, or planned since.

    A plan is only valid for the orders exactly as they were when it was
    made. Approving it after an edit would run old quantities or deadlines.
    """
    changed = []
    for order in plan.get("orders", []):
        current = database.get_order(order["id"])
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
        stale = changed_orders(plan)
        if stale:
            return _fail(
                plan_id,
                f"order(s) {', '.join(stale)} changed after this plan was made; "
                "ask for a new plan",
            )

        key = os.getenv("MANAGER_KEY", "").strip()
        if not key:
            return _fail(plan_id, "the bot is missing MANAGER_KEY")

        base = factory_url()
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
        for order in plan.get("orders", []):
            try:
                database.update_order_status(order["id"], "planned")
            except ValueError:
                pass  # The order is not in the DB; the plan is still queued.

    jobs = plan.get("jobs", [])
    lines = [
        f"✅ Plan {plan_id} approved and queued by the factory controller.",
        f"Approval: {approval_id} | Controller clock: {_hm(clock)}",
        f"{len(jobs)} job(s) queued:",
    ]
    for job in jobs[:MAX_CARD_LINES]:
        lines.append(
            f"• {job['machine_id']} {job['order_id']} {job['units']}u "
            f"{_hm(job['start_at'])}–{job['end_at'][11:]}"
        )
    if len(jobs) > MAX_CARD_LINES:
        lines.append(f"• … and {len(jobs) - MAX_CARD_LINES} more")
    lines.append("Machines start at their queued times as the simulated clock advances.")
    return _short("\n".join(lines))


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


def decision_keyboard(plan_id: str) -> InlineKeyboardMarkup:
    # The approval ID does not exist yet; only the plan ID goes in the button.
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✅ Approve", callback_data=f"approve:{plan_id}"),
                InlineKeyboardButton("❌ Reject", callback_data=f"reject:{plan_id}"),
            ]
        ]
    )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "👋 Hi! I'm SolarFlow AI.\n"
        "Ask me in plain English, for example:\n"
        "• What orders are active?\n"
        "• Add order ORD-20: 300 units by 2026-12-17T16:00, priority 1\n"
        "• Plan all active orders\n\n"
        "I only propose plans. Nothing starts until you press Approve.\n"
        + SIMULATION_LABEL
    )


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Send the manager's text to the real agent and show its answer."""
    user_id = update.effective_user.id
    text = update.message.text or ""

    try:
        result = await asyncio.to_thread(ask_agent, user_id, text)
    except Exception as error:  # Configuration errors such as a missing key.
        await update.message.reply_text(
            f"⚠️ The agent could not run ({type(error).__name__}: {error}). "
            "Nothing was scheduled."
        )
        return

    await update.message.reply_text(_short(plain_text(result.get("reply") or "(no reply)")))

    plan_id = result.get("pending_plan_id")
    if not plan_id:
        return
    plan = await asyncio.to_thread(database.get_plan, plan_id)
    if plan is None:
        await update.message.reply_text(
            f"⚠️ Plan {plan_id} could not be loaded. Nothing was scheduled."
        )
        return
    await update.message.reply_text(
        format_plan_card(plan_id, plan),
        reply_markup=decision_keyboard(plan_id),
    )


async def handle_decision(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle the Approve or Reject button."""
    query = update.callback_query
    await query.answer()

    action, _, plan_id = (query.data or "").partition(":")
    if action not in ("approve", "reject") or not plan_id:
        await query.edit_message_text("⚠️ Unknown button. Nothing was started.")
        return

    if not is_manager(update.effective_user.id):
        await query.edit_message_text(
            "⛔ Only the factory manager can approve or reject plans. Nothing was started."
        )
        return

    if action == "approve":
        outcome = await asyncio.to_thread(approve_plan, plan_id)
    else:
        outcome = await asyncio.to_thread(reject_plan, plan_id)
    await query.edit_message_text(outcome)


def build_application(token: str) -> Application:
    app = Application.builder().token(token).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    app.add_handler(CallbackQueryHandler(handle_decision))
    return app


def main() -> None:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit("Missing TELEGRAM_BOT_TOKEN in .env")
    if not os.getenv("MANAGER_KEY", "").strip():
        raise SystemExit("Missing MANAGER_KEY in .env; approvals cannot be enforced")

    database.init_db()
    print("SolarFlow bot is running. Press Ctrl+C to stop.")
    build_application(token).run_polling()


if __name__ == "__main__":
    main()
