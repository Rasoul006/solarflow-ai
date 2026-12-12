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
import sys
from pathlib import Path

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
from approval import (  # Shared with the terminal chat (src/cli.py).
    SIMULATION_LABEL,
    approve_plan,
    format_plan_card,
    is_manager,
    plain_text,
    reject_plan,
    short,
)

load_dotenv()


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

    await update.message.reply_text(short(plain_text(result.get("reply") or "(no reply)")))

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
