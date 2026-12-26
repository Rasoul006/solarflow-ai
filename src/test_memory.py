"""Tests for what the bot remembers and how it behaves when something stops it.

Run from the project root:

    python src/test_memory.py

No API key, Telegram connection, or controller is needed.
"""

from __future__ import annotations

import asyncio
import os
import sqlite3
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import agent
import approval
import database
import telegram_bot
import texts
from telegram import Chat, Message, Update, User, Voice
from telegram.error import Conflict

CLOCK = "2026-12-28T14:00"
ORDER = {"name": "أبو محمد", "units": 300, "deadline": "2026-12-30T16:00", "priority": 2}


def check(label: str, condition: bool, detail: object = "") -> None:
    if not condition:
        raise AssertionError(f"FAIL  {label}  {detail}")
    print(f"PASS  {label}")


def get_json(url: str, timeout: float = 10.0) -> dict:
    if "/clock" in url:
        return {"clock": CLOCK}
    if "/changes" in url:
        return {"revision": 0, "changes": []}
    if "/approvals" in url:
        return {"approvals": [{"id": "A"}]}
    raise ValueError(url)


def say(text: str, stop: str = "end_turn"):
    return SimpleNamespace(content=[{"type": "text", "text": text}] if text else [], stop_reason=stop)


def use(name: str, arguments: dict, stop: str = "tool_use"):
    return SimpleNamespace(content=[{"type": "tool_use", "id": "t1", "name": name, "input": arguments}], stop_reason=stop)


class Client:
    def __init__(self, *replies):
        self.replies, self.calls, self.messages = list(replies), [], self

    def create(self, **request):
        self.calls.append({**request, "messages": list(request["messages"])})
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def fresh() -> agent.AgentContext:
    with sqlite3.connect(os.environ["SOLARFLOW_DB"]) as conn:
        for table in ("orders", "plans", "chat_messages", "plan_drafts"):
            conn.execute(f"DELETE FROM {table}")
    conn.close()
    return agent.AgentContext(get_json=get_json, post_json=lambda *a, **k: {}, solar_curve=lambda *a, **k: [])


def ask(text: str, client: Client, context, **kwargs) -> dict:
    return agent.ask_agent(1, text, client=client, context=context, **kwargs)


def test_state() -> None:
    context = fresh()
    database.save_order("ORD-1", 300, "2026-12-30T16:00", 2, name="أبو محمد")
    database.save_order("ORD-2", 100, "2026-12-27T16:00", 2, name="مخبز السلام")
    database.update_order_status("ORD-2", "done")
    context.last_plans["solarflow"] = {"jobs": [{"order_id": "ORD-1", "start_at": "2026-12-28T15:00"}], "orders": [], "totals": {}}
    result = ask("اعمل خطة", Client(use("propose_plan", {}), say("هاي الخطة")), context)
    client = Client(say("رفضتها"))
    approval.reject_plan(result["pending_plan_id"], "ar")
    ask("شو صار بالخطة؟", client, context)
    system = client.calls[0]["system"]
    check("the model is told a card was rejected by a button",
          f"{result['pending_plan_id']}: rejected by the manager" in system, system[-600:])
    check("the model always gets the open and finished orders and the factory time",
          "(1): أبو محمد" in system and "Recently finished orders: مخبز السلام" in system and CLOCK in system)
    check("the order list also names finished orders",
          agent.run_tool("list_orders", {}, context)["recently_finished"][0]["name"] == "مخبز السلام")
    context.last_plans["split_two_machines"] = {"jobs": [{"start_at": "2026-12-28T13:00"}]}
    ask("طيب", Client(say("تمام")), context)
    check("a computed plan that should have started is dropped", "split_two_machines" not in context.last_plans)


def test_failures() -> None:
    context = fresh()
    result = ask("ضيف طلب أبو محمد", Client(use("add_order", ORDER), TimeoutError()), context)
    check("a failure says what was saved", "أبو محمد" in result["reply"] and "انحفظ" in result["reply"], result)
    check("a failed turn stays in memory",
          [m["role"] for m in database.get_chat_history(1)] == ["user", "assistant"])
    again = agent.run_tool("add_order", ORDER, context)
    check("the same order sent again is recognised, not refused or doubled",
          again.get("already_saved") and len(database.get_active_orders()) == 1, again)
    clash = agent.run_tool("add_order", {**ORDER, "units": 5}, context)
    check("a different order with the same name is still refused", "already" in clash.get("error", ""), clash)

    client = Client(say("", "max_tokens"), say("الجواب كامل"))
    result = ask("خطة", client, context)
    check("an answer that hits the cap is asked for again with more room",
          result["reply"] == "الجواب كامل" and client.calls[1]["max_tokens"] > client.calls[0]["max_tokens"]
          and len(client.calls[1]["messages"]) == len(client.calls[0]["messages"]))
    cut = use("cancel_order", {"order": "أبو محمد"}, "max_tokens")
    result = ask("الغي", Client(cut, cut), context)
    check("a cut tool call is never run", len(database.get_active_orders()) == 1 and "⚠️" in result["reply"], result)

    limit, agent.TURN_SECONDS = agent.TURN_SECONDS, 0.0
    try:
        result = ask("خطة", Client(), context)
    finally:
        agent.TURN_SECONDS = limit
    check("a turn over its time ends with an answer", "وقت أطول" in result["reply"], result)


def test_history() -> None:
    context = fresh()
    ask("طلب أبو محمد لا تلمسه", Client(say("تمام")), context)
    for number in range(30):
        agent.remember_alert(1, f"تنبيه {number}")
    client = Client(say("أبو محمد"))
    ask("مين قلتلك ما تلمسه؟", client, context)
    sent = str(client.calls[0]["messages"])
    check("alerts do not push the conversation out", "لا تلمسه" in sent and "تنبيه 29" in sent and "تنبيه 3'" not in sent, sent)

    old = (datetime.now() - timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%S")
    with sqlite3.connect(os.environ["SOLARFLOW_DB"]) as conn:
        conn.execute("UPDATE chat_messages SET created_at = ?", (old,))
    conn.close()
    client = Client(say("نعم"))
    ask("متذكر؟", client, context)
    check("a chat is remembered after five quiet hours", len(client.calls[0]["messages"]) > 1)

    fresh()
    agent.remember_alert(1, "تغير توقع الشمس")
    client = Client(say("تمام"))
    ask("اقترحها", client, context)
    messages = client.calls[0]["messages"]
    check("a reply to an alert that opens the chat still sees the alert",
          messages[0]["role"] == "user" and "تغير توقع الشمس" in messages[1]["content"], messages)


def test_old_database() -> None:
    previous = os.environ["SOLARFLOW_DB"]
    with tempfile.TemporaryDirectory() as directory:
        os.environ["SOLARFLOW_DB"] = str(Path(directory) / "old.db")
        with sqlite3.connect(os.environ["SOLARFLOW_DB"]) as conn:
            conn.execute("CREATE TABLE chat_messages (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,"
                         " role TEXT NOT NULL, text TEXT NOT NULL, created_at TEXT NOT NULL)")
            conn.execute("INSERT INTO chat_messages (user_id, role, text, created_at) VALUES (1, 'user', 'قديمة', ?)",
                         (datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),))
        conn.close()
        try:
            database.init_db()
            database.init_db()
            agent.remember_alert(1, "تنبيه")
            check("the live database keeps its chat after the update",
                  [m["text"] for m in database.get_chat_history(1)] == ["قديمة", "تنبيه"])
        finally:
            os.environ["SOLARFLOW_DB"] = previous


class Bot:
    """Collects what the handlers send."""

    def __init__(self):
        self.sent: list[str] = []

    async def send_message(self, _chat_id, text, **_):
        self.sent.append(text)

    def message(self, text=None, **extra):
        message = SimpleNamespace(text=text, reply_to_message=None, **extra)

        async def reply_text(reply, reply_markup=None):
            self.sent.append(reply)
            return SimpleNamespace(delete=self.nothing)

        message.reply_text = reply_text
        return message

    async def nothing(self):
        pass


def update(message, edited: bool = False):
    return SimpleNamespace(effective_user=SimpleNamespace(id=1), effective_chat=None,
                           message=None if edited else message, edited_message=message if edited else None)


def test_telegram() -> None:
    fresh()
    bot, seen = Bot(), []
    real = telegram_bot.ask_agent, telegram_bot.approve_plan

    def slow(_user, text, about=""):
        seen.append((text, about))
        time.sleep(0.2)
        return {"reply": f"جواب {text}", "pending_plan_id": "PLAN-x" if "خطة" in text else None}

    plan = {"jobs": [], "orders": [], "totals": {}, "plan_id": "PLAN-x"}
    database.create_plan(plan)
    approved = []
    telegram_bot.ask_agent = slow
    telegram_bot.approve_plan = lambda plan_id, lang="en": approved.append(plan_id) or "✅ اعتمدت"
    data: dict = {}
    context = SimpleNamespace(user_data=data)
    try:
        async def two():
            await asyncio.gather(*(telegram_bot.handle_message(update(bot.message(t)), context) for t in ("أ", "ب")))

        asyncio.run(two())
        answers = [t for t in bot.sent if t.startswith("جواب")]
        check("two quick messages are answered in order, and the second is told to wait",
              [t[0] for t in seen] == ["أ", "ب"] and len(answers) == 2
              and texts.BOT_TEXT["queued"]["ar"] in bot.sent, bot.sent)

        asyncio.run(telegram_bot.handle_message(update(bot.message("ج معدلة"), edited=True), context))
        check("an edited message is handled as a correction", "edited" in seen[-1][1], seen[-1])
        reply = bot.message("هاد")
        reply.reply_to_message = SimpleNamespace(text="تنبيه M2")
        asyncio.run(telegram_bot.handle_message(update(reply), context))
        check("the message being replied to reaches the agent", "تنبيه M2" in seen[-1][1], seen[-1])

        asyncio.run(telegram_bot.handle_message(update(bot.message("موافق")), context))
        check("موافق without a card goes to the agent", not approved and seen[-1][0] == "موافق")
        asyncio.run(telegram_bot.handle_message(update(bot.message("اعمل خطة")), context))
        asyncio.run(telegram_bot.handle_message(update(bot.message("نعم")), context))
        check("a plain yes never approves", not approved)
        asyncio.run(telegram_bot.handle_message(update(bot.message("موافق")), context))
        check("a card followed by another answer needs its button", not approved)
        asyncio.run(telegram_bot.handle_message(update(bot.message("اعمل خطة")), context))
        agent.remember_alert(1, "M2 توقفت")
        asyncio.run(telegram_bot.handle_message(update(bot.message("موافق")), context))
        check("an alert after the card blocks written approval", not approved)
        asyncio.run(telegram_bot.handle_message(update(bot.message("اعمل خطة")), context))
        database.add_chat_message(1, "assistant", "هاي الخطة")
        asyncio.run(telegram_bot.handle_message(update(bot.message("موافق.")), context))
        check("موافق right after a card approves that plan once", approved == ["PLAN-x"] and "card" not in data, approved)

        asyncio.run(telegram_bot.text_only(update(bot.message()), context))
        check("a voice note gets an answer", bot.sent[-1] == texts.BOT_TEXT["text_only"]["ar"])
    finally:
        telegram_bot.ask_agent, telegram_bot.approve_plan = real

    long = "\n".join(["سطر طويل " * 20] * 60)
    pieces = telegram_bot.parts(long)
    check("a long reply is split, not cut",
          "\n".join(pieces) == long and all(len(p) <= telegram_bot.MESSAGE_LIMIT for p in pieces))


def test_routing() -> None:
    app = telegram_bot.build_application("1:test")
    check("buttons do not wait for the agent", app.concurrent_updates > 1)
    user, chat, now = User(1, "a", False), Chat(1, "private"), datetime.now()

    def handler(item):
        return next((h.callback.__name__ for h in app.handlers[0] if h.check_update(item)), None)

    voice = Message(1, now, chat, from_user=user, voice=Voice("a", "b", 3))
    words = Message(2, now, chat, from_user=user, text="مرحبا")
    check("voice, text, and edited text reach their handlers",
          (handler(Update(1, message=voice)), handler(Update(2, message=words)), handler(Update(3, edited_message=words)))
          == ("text_only", "handle_message", "handle_message"))


def test_two_copies() -> None:
    bot = Bot()
    context = SimpleNamespace(bot=bot, bot_data={}, error=Conflict("terminated by other getUpdates request"))
    previous = os.environ.get("MANAGER_USER_ID")
    os.environ["MANAGER_USER_ID"] = "1"
    try:
        for _ in range(3):
            asyncio.run(telegram_bot.on_error(None, context))
        check("a short overlap while deploying is not reported", bot.sent == [])
        for _ in range(5):
            asyncio.run(telegram_bot.on_error(None, context))
        check("a second running copy is reported once", bot.sent == [texts.BOT_TEXT["two_copies"]["ar"]], bot.sent)
    finally:
        os.environ.pop("MANAGER_USER_ID") if previous is None else os.environ.update(MANAGER_USER_ID=previous)


def main() -> None:
    with tempfile.TemporaryDirectory() as directory:
        os.environ["SOLARFLOW_DB"] = str(Path(directory) / "run.db")
        os.environ["FACTORY_URL"] = "http://127.0.0.1:1"
        os.environ.pop("MANAGER_USER_ID", None)
        database.init_db()
        for test in (test_state, test_failures, test_history, test_old_database, test_telegram,
                     test_routing, test_two_copies):
            test()
    print("All memory tests passed.")


if __name__ == "__main__":
    main()
