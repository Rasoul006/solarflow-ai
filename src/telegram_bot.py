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
import time
from pathlib import Path

from dotenv import load_dotenv
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import Conflict, NetworkError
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
from agent import (  # No fallback: a missing agent must fail loudly.
    AgentContext,
    ask_agent,
    forget_conversation,
    monitor_approved_plans,
    react_to_changes,
    remember_alert,
)
from approval import (  # Shared with the terminal chat (src/cli.py).
    MESSAGE_LIMIT,
    PRIORITY_GUIDE,
    approve_draft,
    approve_plan,
    format_draft_card,
    format_plan_card,
    is_manager,
    plain_text,
    record_reject_reason,
    reject_draft,
    reject_plan,
    short,
)
import notices
import texts
from forecast_watch import prime as prime_forecast_notices, write_notice

load_dotenv()

# Slow or unstable internet must not lose a reply: wait longer than the
# library's 5-second default, and retry a failed send a few times.
NETWORK_TIMEOUT = 30.0
SEND_ATTEMPTS = 3
RETRY_DELAY = 2.0
TYPING_INTERVAL = 4.0
WORKING_TEXT = {
    "ar": "⏳ عم اشتغل عليها… (الخطة ممكن تاخد لحد دقيقة)",
    "en": "⏳ Working on it… (planning can take up to a minute)",
}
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
    if isinstance(error, Conflict):
        await warn_two_copies(context)
        return
    message = getattr(update, "effective_message", None)
    if message is not None:
        user = getattr(update, "effective_user", None)
        lang = await asyncio.to_thread(texts.manager_language, user.id) if user else texts.default_language()
        await send_with_retry(lambda: message.reply_text(texts.BOT_TEXT["error"][lang]))


# Telegram reports a conflict about every 35 seconds while two copies run. A
# deployment overlaps for a moment only, so one or two are not worth a message.
CONFLICTS_BEFORE_WARNING = 4
CONFLICT_WINDOW = 300.0
CONFLICT_WARNING_EVERY = 3600.0


async def warn_two_copies(context) -> bool:
    """Tell the manager that a second copy of the bot takes some messages."""
    now = time.monotonic()
    data = context.bot_data
    data["conflicts"] = [at for at in data.get("conflicts", []) if now - at < CONFLICT_WINDOW] + [now]
    warned = data.get("conflict_warned")
    if len(data["conflicts"]) < CONFLICTS_BEFORE_WARNING or (
        warned is not None and now - warned < CONFLICT_WARNING_EVERY
    ):
        return False
    manager = os.getenv("MANAGER_USER_ID", "").strip()
    if not manager.isdigit():
        return False
    data["conflict_warned"] = now
    lang = await asyncio.to_thread(texts.manager_language, int(manager))
    await send_with_retry(lambda: context.bot.send_message(int(manager), texts.BOT_TEXT["two_copies"][lang]))
    return True


BUTTONS = {"ar": ("✅ موافقة", "❌ رفض"), "en": ("✅ Approve", "❌ Reject")}


def decision_keyboard(plan_id: str, draft: bool = False, lang: str = "en") -> InlineKeyboardMarkup:
    # The approval ID does not exist yet; only the plan (or draft) ID goes in
    # the button. A draft becomes a plan only when Approve is pressed.
    suffix = "_draft" if draft else ""
    approve, reject = BUTTONS["ar" if lang == "ar" else "en"]
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(approve, callback_data=f"approve{suffix}:{plan_id}"),
                InlineKeyboardButton(reject, callback_data=f"reject{suffix}:{plan_id}"),
            ]
        ]
    )


def welcome_text(lang: str) -> str:
    """The first message: what the bot does, priorities, and the dashboard link."""
    lang = "ar" if lang == "ar" else "en"
    priorities = texts.PRIORITY_GUIDE.get(lang, PRIORITY_GUIDE)
    return (
        texts.WELCOME[lang].format(priorities=priorities)
        + "\n\n" + texts.DASHBOARD_LINE[lang].format(url=texts.dashboard_url())
    )


WELCOME_TEXT = welcome_text("en")  # Kept for older imports and tests.

# How often the bot looks for dashboard changes (weather events, reset).
# A cheap HTTP call; the AI model is not used for it.
CHANGE_POLL_SECONDS = float(os.getenv("CHANGE_POLL_SECONDS", "30") or 0)


def message_of(update: Update):
    """The new or edited message of an update."""
    return getattr(update, "message", None) or getattr(update, "edited_message", None)


async def refuse_stranger(update: Update) -> bool:
    """Tell anyone but the manager that the bot is private. True when refused.

    Every message costs model credit and can change orders, so with
    MANAGER_USER_ID set only that person is served.
    """
    user_id = update.effective_user.id
    if is_manager(user_id):
        return False
    message = message_of(update)
    if message is not None:
        await send_with_retry(lambda: message.reply_text(
            "⛔ هالبوت خاص بمدير المصنع.\nThis bot is private to the factory manager.\n"
            f"Telegram ID: {user_id}"
        ))
    return True


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await refuse_stranger(update):
        return
    lang = await asyncio.to_thread(texts.manager_language, update.effective_user.id)
    await send_with_retry(lambda: update.message.reply_text(welcome_text(lang)))


async def new_conversation(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/new: forget the conversation and start fresh."""
    if await refuse_stranger(update):
        return
    lang = await asyncio.to_thread(texts.manager_language, update.effective_user.id)
    await asyncio.to_thread(forget_conversation, update.effective_user.id)
    await send_with_retry(lambda: update.message.reply_text(texts.BOT_TEXT["new_chat"][lang]))


async def text_only(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Voice notes, photos, and files get an answer instead of silence."""
    if await refuse_stranger(update):
        return
    lang = await asyncio.to_thread(texts.manager_language, update.effective_user.id)
    await send_with_retry(lambda: update.message.reply_text(texts.BOT_TEXT["text_only"][lang]))


async def send_report(message, path: str) -> None:
    """Send a report PDF as a file in the chat."""
    file = Path(path)
    if not file.is_file():
        await send_with_retry(lambda: message.reply_text(f"⚠️ The report file {file.name} was not found."))
        return

    async def upload():
        with file.open("rb") as handle:
            return await message.reply_document(handle, filename=file.name)

    if await send_with_retry(upload) is None:
        print(f"[network] report {file.name} was not delivered")


def reason_keyboard(plan_id: str, lang: str) -> InlineKeyboardMarkup:
    """Quick reasons after a rejection; the agent then proposes a better plan."""
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton(reason[lang], callback_data=f"why:{plan_id}:{code}")]
         for code, reason in texts.REJECT_REASONS.items()]
    )


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Send the manager's text to the real agent and show its answer."""
    if await refuse_stranger(update):
        return
    user_id = update.effective_user.id
    message = message_of(update)
    text = message.text or ""
    user_data = getattr(context, "user_data", None)
    if user_data and user_data.get("card") and texts.is_approval(text) and not agent_lock(user_id).locked():
        action, card_id = user_data["card"]
        # An alert after the card may be what the manager is agreeing to.
        if not await asyncio.to_thread(database.last_message_is_alert, user_id):
            user_data.pop("card", None)
            approve = approve_draft if action == "approve_draft" else approve_plan
            outcome = await asyncio.to_thread(approve, card_id, lang=texts.language_of(text))
            await send_with_retry(lambda: message.reply_text(outcome))
            return
    waiting = user_data.pop("reason_for", None) if user_data is not None else None
    if waiting:
        # The manager picked "another reason" and now wrote it.
        await asyncio.to_thread(record_reject_reason, waiting, "other", text)
        text = texts.reason_for_agent(waiting, "other", texts.language_of(text), text)
    await answer_with_agent(update, message, user_id, text, user_data, about_message(update, message))


QUOTE_LIMIT = 600


def about_message(update: Update, message) -> str:
    """What the text alone does not say: it was edited, or it answers an older message."""
    about = ""
    if getattr(update, "message", None) is None:
        about += (
            "[The manager edited an earlier message; this is its corrected text. Apply only what "
            "differs from what was already done, and do not add the same order twice.]\n"
        )
    replied = getattr(message, "reply_to_message", None)
    quoted = (getattr(replied, "text", None) or "").strip() if replied is not None else ""
    if quoted:
        about += f'[The manager is replying to this earlier message: "{quoted[:QUOTE_LIMIT]}"]\n'
    return about


_AGENT_LOCKS: dict[int, asyncio.Lock] = {}
_NOTES: set[asyncio.Task] = set()  # Keeps short background sends alive.


def agent_lock(user_id: int) -> asyncio.Lock:
    """One agent run at a time per manager; buttons and commands do not wait for it."""
    return _AGENT_LOCKS.setdefault(user_id, asyncio.Lock())


async def answer_with_agent(update: Update, message, user_id: int, text: str,
                            user_data: dict | None = None, about: str = "") -> None:
    """Answer messages in the order they came; say so when one has to wait."""
    lock = agent_lock(user_id)
    if lock.locked():
        # Not awaited: taking the place in the queue must come first.
        note = asyncio.create_task(
            send_with_retry(lambda: message.reply_text(texts.BOT_TEXT["queued"][texts.language_of(text)]))
        )
        _NOTES.add(note)
        note.add_done_callback(_NOTES.discard)
    async with lock:
        await _answer_with_agent(update, message, user_id, text, user_data, about)


def parts(text: str) -> list[str]:
    """A long reply as several messages, cut at line ends where possible."""
    pieces = []
    while len(text) > MESSAGE_LIMIT:
        cut = text.rfind("\n", MESSAGE_LIMIT // 2, MESSAGE_LIMIT)
        cut = cut if cut > 0 else MESSAGE_LIMIT
        pieces.append(text[:cut])
        text = text[cut:].lstrip("\n")
    return [*pieces, text]


async def _answer_with_agent(update: Update, message, user_id: int, text: str,
                             user_data: dict | None, about: str) -> None:
    """Run the agent on ``text`` and reply under ``message``, with a card if it proposes."""
    if user_data is not None:
        user_data.pop("card", None)  # A written approval counts only right after a card.
    lang = texts.language_of(text)
    if text.startswith("[Plan "):
        lang = await asyncio.to_thread(texts.manager_language, user_id)
    first = not await asyncio.to_thread(database.get_chat_history, user_id)
    working = await send_with_retry(lambda: message.reply_text(WORKING_TEXT[lang]))
    stop_typing = asyncio.Event()
    typing = asyncio.create_task(keep_typing(update, stop_typing))
    try:
        result = await asyncio.to_thread(ask_agent, user_id, text, **({"about": about} if about else {}))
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
        await send_with_retry(lambda: message.reply_text(failure))
        return

    reply = plain_text(result.get("reply") or "(no reply)")
    if first:
        # The first message of a conversation carries the dashboard link.
        reply += "\n\n" + texts.DASHBOARD_LINE[lang].format(url=texts.dashboard_url())
    for part in parts(reply):
        await send_with_retry(lambda: message.reply_text(part))
    for path in result.get("files") or []:
        await send_report(message, path)

    draft_id = result.get("pending_draft_id")
    if draft_id:
        draft = await asyncio.to_thread(database.get_draft, draft_id)
        if draft is None:
            await send_with_retry(
                lambda: message.reply_text(f"⚠️ Draft {draft_id} could not be loaded. Nothing was scheduled.")
            )
            return
        card = format_draft_card(draft, lang=lang)
        sent = await send_with_retry(
            lambda: message.reply_text(card, reply_markup=decision_keyboard(draft_id, draft=True, lang=lang))
        )
        if sent is not None and user_data is not None:
            user_data["card"] = ("approve_draft", draft_id)
        return

    plan_id = result.get("pending_plan_id")
    if not plan_id:
        return
    plan = await asyncio.to_thread(database.get_plan, plan_id)
    if plan is None:
        await send_with_retry(
            lambda: message.reply_text(
                f"⚠️ Plan {plan_id} could not be loaded. Nothing was scheduled."
            )
        )
        return
    card = format_plan_card(plan_id, plan, lang=lang)
    sent = await send_with_retry(
        lambda: message.reply_text(card, reply_markup=decision_keyboard(plan_id, lang=lang))
    )
    if sent is None:
        print(f"[network] plan card for {plan_id} was not delivered; it stays pending_approval.")
    elif user_data is not None:
        user_data["card"] = ("approve", plan_id)


async def handle_decision(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle the Approve or Reject button."""
    query = update.callback_query
    try:
        await query.answer()
    except NetworkError:
        pass  # Only stops the button spinner; the decision still runs.

    if (query.data or "").startswith("why:"):
        await handle_reason(update, context)
        return

    action, _, plan_id = (query.data or "").partition(":")
    if action not in ("approve", "reject", "approve_draft", "reject_draft") or not plan_id:
        await send_with_retry(lambda: query.edit_message_text("⚠️ Unknown button. Nothing was started."))
        return

    if not is_manager(update.effective_user.id):
        await send_with_retry(
            lambda: query.edit_message_text(
                "⛔ Only the factory manager can approve or reject plans. Nothing was started."
            )
        )
        return

    lang = await asyncio.to_thread(texts.manager_language, update.effective_user.id)
    if action == "approve":
        outcome = await asyncio.to_thread(approve_plan, plan_id, lang=lang)
    elif action == "reject":
        outcome = await asyncio.to_thread(reject_plan, plan_id, lang)
        if outcome.startswith("❌"):
            await send_with_retry(lambda: query.edit_message_text(outcome))
            await send_with_retry(
                lambda: query.message.reply_text(
                    texts.REASON_QUESTION[lang], reply_markup=reason_keyboard(plan_id, lang)
                )
            )
            return
    elif action == "approve_draft":
        outcome = await asyncio.to_thread(approve_draft, plan_id, lang=lang)
    else:
        outcome = await asyncio.to_thread(reject_draft, plan_id, lang)
    await send_with_retry(lambda: query.edit_message_text(outcome))


async def handle_reason(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """The manager picked why a plan was rejected: ask the agent for a better plan."""
    query = update.callback_query
    parts = (query.data or "").split(":", 2)
    plan_id, code = (parts[1], parts[2]) if len(parts) == 3 else ("", "")
    if code not in texts.REJECT_REASONS or not plan_id:
        await send_with_retry(lambda: query.edit_message_text("⚠️ Unknown button."))
        return
    if not is_manager(update.effective_user.id):
        await send_with_retry(lambda: query.edit_message_text("⛔ Only the factory manager can do this."))
        return
    lang = await asyncio.to_thread(texts.manager_language, update.effective_user.id)
    if code == "other":
        user_data = getattr(context, "user_data", None)
        if user_data is not None:
            user_data["reason_for"] = plan_id
        await send_with_retry(lambda: query.edit_message_text(texts.REASON_ASK_TEXT[lang]))
        return
    label = texts.REJECT_REASONS[code][lang]
    await send_with_retry(lambda: query.edit_message_text(label))
    await asyncio.to_thread(record_reject_reason, plan_id, code)
    await answer_with_agent(
        update, query.message, update.effective_user.id,
        texts.reason_for_agent(plan_id, code, lang),
        getattr(context, "user_data", None),
    )


async def run_monitor_once(bot, chat_id: int, alerted: set[str]) -> int:
    """Check the latest approved plan once against the real forecast.

    Returns how many alerts were sent. A qualifying solar drop sends one
    comparison notice, never a plan card: nothing is proposed or changed.
    """
    alerts = await asyncio.to_thread(monitor_approved_plans, None, alerted)
    return await send_alerts(bot, chat_id, alerts)


async def send_alerts(bot, chat_id: int, alerts: list[dict]) -> int:
    """Send alerts and remember them in the manager's conversation.

    A forecast-change notice is worded by the agent from the Python report
    (or the deterministic fallback). It never carries a plan card or
    Approve/Reject buttons: the manager asks for the card if they want it.
    """
    sent = 0
    for alert in alerts:
        if alert.get("report") is not None:
            text = await asyncio.to_thread(write_notice, chat_id, alert["report"])
        else:
            text = alert["message"]
            await asyncio.to_thread(remember_alert, chat_id, text)
        await send_with_retry(lambda: bot.send_message(chat_id, short(plain_text(text))))
        sent += 1
    return sent


async def monitor_loop(app: Application, alerted: set[str] | None = None) -> None:
    """Background task: re-check approved plans every MONITOR_MINUTES."""
    chat_id = int(os.environ["MANAGER_USER_ID"])
    alerted = alerted if alerted is not None else set()
    while True:
        await asyncio.sleep(MONITOR_MINUTES * 60)
        try:
            await run_monitor_once(app.bot, chat_id, alerted)
        except Exception as error:  # The monitor must never stop the bot.
            print(f"[monitor] {type(error).__name__}: {error}")


async def check_changes_once(bot, chat_id: int, state: dict, alerted: set[str]) -> int:
    """React to new dashboard changes once. Returns how many alerts were sent.

    ``state["revision"]`` is the last change already handled; on the first
    call it is set to the controller's current revision without reporting.
    """
    context = AgentContext()
    since = state.get("revision")
    data = await asyncio.to_thread(
        context.get_json, f"{context.factory_url}/changes?since={since or 0}"
    )
    state["revision"] = int(data.get("revision", 0))
    notice_state = state.setdefault("notices", {})
    if since is None:
        await asyncio.to_thread(notices.prime, context, notice_state)
        return 0
    changes = data.get("changes") or []
    sent = 0
    lang = texts.manager_language(chat_id)
    if changes:
        # Told first: comparing plans below can take a while.
        weather = await asyncio.to_thread(notices.weather_messages, changes, lang)
        sent += await send_alerts(bot, chat_id, [{"message": text} for text in weather])
        alerts = await asyncio.to_thread(react_to_changes, changes, context, alerted, lang)
        sent += await send_alerts(bot, chat_id, alerts)
    messages = await asyncio.to_thread(notices.collect, context, notice_state, lang, changes)
    sent += await send_alerts(bot, chat_id, [{"message": text} for text in messages])
    return sent


async def change_watch_loop(app: Application, alerted: set[str]) -> None:
    """Background task: react to dashboard changes within CHANGE_POLL_SECONDS."""
    chat_id = int(os.environ["MANAGER_USER_ID"])
    state: dict = {}
    while True:
        try:
            await check_changes_once(app.bot, chat_id, state, alerted)
        except Exception as error:  # Controller offline: try again later.
            if state.get("revision") is not None:
                print(f"[changes] {type(error).__name__}: {error}")
        await asyncio.sleep(CHANGE_POLL_SECONDS)


async def start_monitor(app: Application) -> None:
    """post_init hook: start the plan monitor when it can message the manager."""
    if not os.getenv("MANAGER_USER_ID", "").strip().isdigit():
        print("[monitor] off: set MANAGER_USER_ID so alerts know where to go")
        return
    # Shared, so a change reported at once is not reported again an hour later.
    alerted: set[str] = app.bot_data.setdefault("alerted", set())
    # Changes that happened before startup are not reported: mark the
    # current forecast state as already seen.
    try:
        await asyncio.to_thread(prime_forecast_notices)
    except Exception as error:
        print(f"[monitor] startup check skipped ({type(error).__name__}: {error})")
    loop = asyncio.get_running_loop()
    # The loop is already running here; keep references so the tasks are not
    # garbage-collected. (app.create_task warns before polling starts.)
    if CHANGE_POLL_SECONDS > 0:
        app.bot_data["change_task"] = loop.create_task(change_watch_loop(app, alerted))
        print(f"[changes] reacting to dashboard changes every {CHANGE_POLL_SECONDS:g} s")
    if MONITOR_MINUTES <= 0:
        print("[monitor] off (MONITOR_MINUTES=0)")
        return
    app.bot_data["monitor_task"] = loop.create_task(monitor_loop(app, alerted))
    print(f"[monitor] checking approved plans every {MONITOR_MINUTES:g} minute(s)")


def build_application(token: str) -> Application:
    app = (
        Application.builder()
        .token(token)
        # A button must work while the agent is busy; answer_with_agent keeps
        # the messages themselves in order.
        .concurrent_updates(True)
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
    fresh = filters.UpdateType.MESSAGE  # An edited command is not a new one.
    app.add_handler(CommandHandler("start", start, filters=fresh))
    app.add_handler(CommandHandler("new", new_conversation, filters=fresh))
    app.add_handler(MessageHandler(fresh & filters.COMMAND, start))  # /help and other commands.
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    app.add_handler(MessageHandler(
        fresh & (filters.VOICE | filters.AUDIO | filters.PHOTO | filters.VIDEO | filters.VIDEO_NOTE
                 | filters.Document.ALL | filters.Sticker.ALL | filters.LOCATION | filters.CONTACT),
        text_only,
    ))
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
