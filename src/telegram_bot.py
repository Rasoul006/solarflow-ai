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
from telegram.error import NetworkError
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
from agent import ask_agent, monitor_approved_plans  # No fallback: a missing agent must fail loudly.
from approval import (  # Shared with the terminal chat (src/cli.py).
    PRIORITY_GUIDE,
    SIMULATION_LABEL,
    approve_plan,
    format_plan_card,
    is_manager,
    plain_text,
    reject_plan,
    short,
)

load_dotenv()

# Slow or unstable internet must not lose a reply: wait longer than the
# library's 5-second default, and retry a failed send a few times.
NETWORK_TIMEOUT = 30.0
SEND_ATTEMPTS = 3
RETRY_DELAY = 2.0
TYPING_INTERVAL = 4.0
WORKING_TEXT = "⏳ Working on it… (planning can take up to a minute)"
# How often approved plans are re-checked against the latest forecast
# (proposal step 8). 0 turns the monitor off.
MONITOR_MINUTES = float(os.getenv("MONITOR_MINUTES", "60") or 0)


async def send_with_retry(send, *, attempts: int = SEND_ATTEMPTS, delay: float = RETRY_DELAY):
    """Run ``send()`` (a coroutine factory), retrying on network errors.

    Returns the result, or None if every attempt failed. A lost reply is
    logged in one line instead of a page of traceback.
    """
    for attempt in range(1, attempts + 1):
        try:
            return await send()
        except NetworkError as error:
            print(f"[network] send attempt {attempt}/{attempts} failed: {type(error).__name__}: {error}")
            if attempt < attempts:
                await asyncio.sleep(delay * attempt)
    print("[network] giving up on this message; the manager can resend.")
    return None


async def remove_message(message) -> None:
    """Delete a temporary notice such as "Working on it"; ignore failures."""
    if message is None:
        return
    try:
        await message.delete()
    except Exception as error:  # Already gone, too old, or network trouble.
        print(f"[notice] could not remove the working message: {type(error).__name__}")


async def keep_typing(update: Update, stop: asyncio.Event) -> None:
    """Show "typing…" in the chat until ``stop`` is set."""
    chat = getattr(update, "effective_chat", None)
    if chat is None:
        return
    while not stop.is_set():
        try:
            await chat.send_action("typing")
        except Exception:
            pass  # The indicator is only a courtesy.
        try:
            await asyncio.wait_for(stop.wait(), timeout=TYPING_INTERVAL)
        except asyncio.TimeoutError:
            pass


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Log errors briefly and tell the manager when a message was affected."""
    error = context.error
    if isinstance(error, NetworkError):
        print(f"[network] {type(error).__name__}: {error} (the bot keeps running and retries)")
        return
    print(f"[error] {type(error).__name__}: {error}")
    message = getattr(update, "effective_message", None)
    if message is not None:
        await send_with_retry(
            lambda: message.reply_text(
                "⚠️ Something went wrong while handling that message. Nothing was started. Please try again."
            )
        )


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


WELCOME_TEXT = (
    "👋 Hi! I'm SolarFlow AI, the factory's solar-aware production planner.\n"
    "Ask me in plain English or Arabic, for example:\n"
    "• What orders are active?\n"
    "• Add order ORD-21: 300 units by tomorrow 16:00, priority 2\n"
    "• Plan all active orders\n\n"
    + PRIORITY_GUIDE
    + "\n\nI only propose plans. Nothing starts until you press Approve.\n"
    + SIMULATION_LABEL
)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await send_with_retry(lambda: update.message.reply_text(WELCOME_TEXT))


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Send the manager's text to the real agent and show its answer."""
    user_id = update.effective_user.id
    text = update.message.text or ""

    working = await send_with_retry(lambda: update.message.reply_text(WORKING_TEXT))
    stop_typing = asyncio.Event()
    typing = asyncio.create_task(keep_typing(update, stop_typing))
    try:
        result = await asyncio.to_thread(ask_agent, user_id, text)
    except Exception as error:  # Configuration errors such as a missing key.
        result = None
        failure = (
            f"⚠️ The agent could not run ({type(error).__name__}: {error}). "
            "Nothing was scheduled."
        )
    finally:
        stop_typing.set()
        await typing
        await remove_message(working)

    if result is None:
        await send_with_retry(lambda: update.message.reply_text(failure))
        return

    reply = short(plain_text(result.get("reply") or "(no reply)"))
    await send_with_retry(lambda: update.message.reply_text(reply))

    plan_id = result.get("pending_plan_id")
    if not plan_id:
        return
    plan = await asyncio.to_thread(database.get_plan, plan_id)
    if plan is None:
        await send_with_retry(
            lambda: update.message.reply_text(
                f"⚠️ Plan {plan_id} could not be loaded. Nothing was scheduled."
            )
        )
        return
    card = format_plan_card(plan_id, plan)
    sent = await send_with_retry(
        lambda: update.message.reply_text(card, reply_markup=decision_keyboard(plan_id))
    )
    if sent is None:
        print(f"[network] plan card for {plan_id} was not delivered; it stays pending_approval.")


async def handle_decision(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle the Approve or Reject button."""
    query = update.callback_query
    try:
        await query.answer()
    except NetworkError:
        pass  # Only stops the button spinner; the decision still runs.

    action, _, plan_id = (query.data or "").partition(":")
    if action not in ("approve", "reject") or not plan_id:
        await send_with_retry(lambda: query.edit_message_text("⚠️ Unknown button. Nothing was started."))
        return

    if not is_manager(update.effective_user.id):
        await send_with_retry(
            lambda: query.edit_message_text(
                "⛔ Only the factory manager can approve or reject plans. Nothing was started."
            )
        )
        return

    if action == "approve":
        outcome = await asyncio.to_thread(approve_plan, plan_id)
    else:
        outcome = await asyncio.to_thread(reject_plan, plan_id)
    await send_with_retry(lambda: query.edit_message_text(outcome))


async def run_monitor_once(bot, chat_id: int, alerted: set[str]) -> int:
    """Check approved plans once and message the manager about real changes.

    Returns how many alerts were sent. A proposed replacement comes with
    Approve and Reject buttons; nothing changes until the manager decides.
    """
    alerts = await asyncio.to_thread(monitor_approved_plans, None, alerted)
    sent = 0
    for alert in alerts:
        await send_with_retry(lambda: bot.send_message(chat_id, short(alert["message"])))
        new_id = alert.get("proposed_plan_id")
        if new_id:
            plan = await asyncio.to_thread(database.get_plan, new_id)
            if plan is not None:
                card = format_plan_card(new_id, plan)
                await send_with_retry(
                    lambda: bot.send_message(chat_id, card, reply_markup=decision_keyboard(new_id))
                )
        sent += 1
    return sent


async def monitor_loop(app: Application) -> None:
    """Background task: re-check approved plans every MONITOR_MINUTES."""
    chat_id = int(os.environ["MANAGER_USER_ID"])
    alerted: set[str] = set()
    while True:
        await asyncio.sleep(MONITOR_MINUTES * 60)
        try:
            await run_monitor_once(app.bot, chat_id, alerted)
        except Exception as error:  # The monitor must never stop the bot.
            print(f"[monitor] {type(error).__name__}: {error}")


async def start_monitor(app: Application) -> None:
    """post_init hook: start the plan monitor when it can message the manager."""
    if MONITOR_MINUTES <= 0:
        print("[monitor] off (MONITOR_MINUTES=0)")
        return
    if not os.getenv("MANAGER_USER_ID", "").strip().isdigit():
        print("[monitor] off: set MANAGER_USER_ID so alerts know where to go")
        return
    # The loop is already running here; keep a reference so the task is not
    # garbage-collected. (app.create_task warns before polling starts.)
    app.bot_data["monitor_task"] = asyncio.get_running_loop().create_task(monitor_loop(app))
    print(f"[monitor] checking approved plans every {MONITOR_MINUTES:g} minute(s)")


def build_application(token: str) -> Application:
    app = (
        Application.builder()
        .token(token)
        .connect_timeout(NETWORK_TIMEOUT)
        .read_timeout(NETWORK_TIMEOUT)
        .write_timeout(NETWORK_TIMEOUT)
        .pool_timeout(NETWORK_TIMEOUT)
        .get_updates_connect_timeout(NETWORK_TIMEOUT)
        .get_updates_read_timeout(NETWORK_TIMEOUT)
        .get_updates_pool_timeout(NETWORK_TIMEOUT)
        .post_init(start_monitor)
        .build()
    )
    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    app.add_handler(CallbackQueryHandler(handle_decision))
    app.add_error_handler(on_error)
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
