"""Tests for the Telegram approval flow.

Run from the project root:

    python src/test_telegram.py

No Telegram connection, LLM, or controller is needed. The HTTP layer and the
agent are test doubles that exist only in this file; the bot itself has no
fallback. The database is a temporary file.
"""

from __future__ import annotations

import asyncio
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path

import requests

import agent
import database
import telegram_bot

MANAGER_KEY = "test-manager-key-never-shown"

PLAN = {
    "jobs": [
        {
            "machine_id": "M1",
            "order_id": "ORD-1",
            "units": 100,
            "start_at": "2026-12-16T11:00",
            "end_at": "2026-12-16T13:00",
        },
        {
            "machine_id": "M2",
            "order_id": "ORD-2",
            "units": 70,
            "start_at": "2026-12-16T12:00",
            "end_at": "2026-12-16T13:00",
        },
    ],
    "orders": [
        {
            "id": "ORD-1",
            "units": 100,
            "deadline": "2026-12-16T18:00",
            "finish_at": "2026-12-16T13:00",
            "status": "on_time",
            "solar_kwh": 18.5,
            "grid_kwh": 1.5,
            "cost_jod": 0.089,
            "co2_kg": 0.69,
        },
        {
            "id": "ORD-2",
            "units": 70,
            "deadline": "2026-12-17T12:00",
            "finish_at": "2026-12-16T13:00",
            "status": "on_time",
            "solar_kwh": 12.25,
            "grid_kwh": 2.75,
            "cost_jod": 0.162,
            "co2_kg": 1.26,
        },
    ],
    "totals": {
        "solar_kwh": 30.75,
        "grid_kwh": 4.25,
        "cost_jod": 0.251,
        "co2_kg": 1.95,
        "on_time": 2,
        "late": 0,
    },
    "infeasible": [],
    "assumptions": [],
}


def check(label: str, condition: bool, detail: object = "") -> None:
    if condition:
        print(f"PASS  {label}")
    else:
        raise AssertionError(f"FAIL  {label}  {detail}")


class FakeResponse:
    def __init__(self, status_code: int, body: dict):
        self.status_code = status_code
        self._body = body

    def json(self) -> dict:
        return self._body


class FakeHttp:
    """Records every POST and replies from a script, in order."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls: list[dict] = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append({"url": url, "json": json, "headers": headers or {}})
        if not self.replies:
            raise AssertionError(f"unexpected POST {url}")
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def ok_approve() -> FakeResponse:
    return FakeResponse(200, {"approved": True})


def ok_schedule() -> FakeResponse:
    return FakeResponse(200, {"scheduled": True, "clock": "2026-12-16T08:00"})


@contextmanager
def temp_db():
    previous = os.environ.get("SOLARFLOW_DB")
    with tempfile.TemporaryDirectory() as directory:
        os.environ["SOLARFLOW_DB"] = str(Path(directory) / "test.db")
        try:
            database.init_db()
            yield
        finally:
            if previous is None:
                os.environ.pop("SOLARFLOW_DB", None)
            else:
                os.environ["SOLARFLOW_DB"] = previous


def new_plan() -> str:
    for order in PLAN["orders"]:
        if database.get_order(order["id"]) is None:
            database.save_order(order["id"], order["units"], order["deadline"], 1)
    return database.create_plan(dict(PLAN))


def status(plan_id: str) -> str:
    return database.get_plan_record(plan_id)["status"]


# --- Minimal Telegram stand-ins for the async handlers ---------------------


class FakeUser:
    def __init__(self, user_id: int):
        self.id = user_id


class FakeSentMessage:
    def __init__(self, record: dict):
        self.record = record

    async def delete(self):
        self.record["deleted"] = True


class FakeMessage:
    def __init__(self, text: str = ""):
        self.text = text
        self.sent: list[dict] = []

    async def reply_text(self, text, reply_markup=None):
        record = {"text": text, "reply_markup": reply_markup}
        self.sent.append(record)
        return FakeSentMessage(record)

    async def reply_document(self, document, filename=None):
        record = {"document": filename, "size": len(document.read())}
        self.sent.append(record)
        return FakeSentMessage(record)


class FakeQuery:
    def __init__(self, data: str):
        self.data = data
        self.answered = False
        self.edited: list[str] = []
        self.message = FakeMessage()

    async def answer(self):
        self.answered = True

    async def edit_message_text(self, text):
        self.edited.append(text)


class FakeUpdate:
    def __init__(self, user_id: int, message=None, query=None):
        self.effective_user = FakeUser(user_id)
        self.message = message
        self.callback_query = query


def main() -> None:
    previous_env = {
        name: os.environ.get(name)
        for name in ("MANAGER_KEY", "MANAGER_USER_ID", "FACTORY_URL")
    }
    os.environ["MANAGER_KEY"] = MANAGER_KEY
    os.environ["FACTORY_URL"] = "http://factory.test"
    os.environ.pop("MANAGER_USER_ID", None)

    try:
        run_checks()
    finally:
        for name, value in previous_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    print("\nAll telegram tests passed.")


def run_checks() -> None:
    # 0. The bot uses the real agent and has no fake fallback.
    check("the bot imports the real ask_agent", telegram_bot.ask_agent is agent.ask_agent)
    source = Path(telegram_bot.__file__).read_text(encoding="utf-8")
    check(
        "no sample-plan fallback or old approval shape in the bot",
        "Sample Plan" not in source and "needs_approval" not in source and "except ImportError" not in source,
    )

    # 0b. Markdown that Telegram would show raw is stripped from replies.
    cleaned = telegram_bot.plain_text("## Plan\n- **Solar** is __strong__ at noon\n#ORD-1 stays")
    check(
        "bold, underline, and heading marks are stripped",
        cleaned == "Plan\n- Solar is strong at noon\n#ORD-1 stays",
        cleaned,
    )

    # 1. The card shows the plan's own numbers, no internal IDs, and never
    #    calls the factory a simulation.
    card = telegram_bot.format_plan_card("PLAN-0000abcd", PLAN)
    for expected in ("30.75", "4.25", "0.251", "1.95", "On time: 2", "M1, M2"):
        check(f"card shows {expected}", expected in card, card)
    check("the card hides the plan ID", "PLAN-0000abcd" not in card, card)
    check("the card never says simulation", "imulat" not in card, card)
    arabic = telegram_bot.format_plan_card("PLAN-0000abcd", PLAN, lang="ar")
    check("the Arabic card is in Arabic", "خطة مقترحة" in arabic and "شمسي" in arabic, arabic)
    check("the Arabic card uses AM/PM", " م" in arabic or " ص" in arabic, arabic)
    check("the Arabic card never says simulation", "محاكاة" not in arabic, arabic)
    rich_plan = {
        **PLAN,
        "orders": [
            {**PLAN["orders"][0], "energy_class": "B"},
            {**PLAN["orders"][1], "energy_class": "C", "status": "late", "late_hours": 5},
        ],
        "totals": {**PLAN["totals"], "class_a": 0, "class_b": 1, "class_c": 1},
        "comparison": {
            "saved": {"cost_jod": 1.234, "co2_kg": 5.67, "grid_kwh": 12.3},
            "saved_percent": {"cost_jod": 40.1, "co2_kg": 39.0, "grid_kwh": 39.0},
        },
    }
    rich = telegram_bot.format_plan_card("PLAN-0000abcd", rich_plan)
    check("the card shows the class counts", "A solar only: 0 | B needs grid: 1 | C late/cannot meet: 1" in rich, rich)
    check("the card tags each order with its class", "ORD-1 [B]" in rich and "ORD-2 [C]" in rich, rich)
    check("the card flags a late order", "LATE by 5 h" in rich, rich)
    check("the card shows savings against the baseline", "saves 1.234 JOD (40.1%)" in rich, rich)
    warned = telegram_bot.format_plan_card(
        "PLAN-0000abcd", {**PLAN, "solar_warning": "The real solar forecast could not be fetched for 2026-12-16"}
    )
    check("the card shows a solar forecast warning", "could not be fetched for 2026-12-16" in warned, warned)
    check("a normal card has no forecast warning", "could not be fetched" not in card, card)
    keyboard = telegram_bot.decision_keyboard("PLAN-0000abcd")
    buttons = [button.callback_data for button in keyboard.inline_keyboard[0]]
    check(
        "buttons carry the plan ID, not an approval ID",
        buttons == ["approve:PLAN-0000abcd", "reject:PLAN-0000abcd"],
        buttons,
    )

    # 2. Approve: /approve then /schedule, once each, with the key header.
    with temp_db():
        plan_id = new_plan()
        http = FakeHttp([ok_approve(), ok_schedule()])
        message = telegram_bot.approve_plan(plan_id, http=http)

        urls = [call["url"] for call in http.calls]
        check("approve makes exactly two calls", len(urls) == 2, urls)
        check(
            "first call registers the approval",
            urls[0].startswith("http://factory.test/approve/APR-"),
            urls,
        )
        check("second call schedules the plan", urls[1] == "http://factory.test/schedule", urls)
        approval_id = urls[0].rsplit("/", 1)[1]
        check("approval ID has the contract format", len(approval_id) == 16, approval_id)
        check(
            "approve sends the manager key header",
            http.calls[0]["headers"].get("X-Manager-Key") == MANAGER_KEY,
        )
        check(
            "approve sends the plan ID",
            http.calls[0]["json"] == {"plan_id": plan_id},
            http.calls[0]["json"],
        )
        check(
            "schedule never sends the key",
            "X-Manager-Key" not in http.calls[1]["headers"],
        )
        sent = http.calls[1]["json"]
        check("schedule uses the same approval ID", sent["approval_id"] == approval_id, sent)
        check(
            "schedule sends the exact stored plan",
            sent["plan"] == database.get_plan(plan_id),
            sent["plan"],
        )
        record = database.get_plan_record(plan_id)
        check("plan is scheduled only after the controller agreed", record["status"] == "scheduled", record)
        check("plan keeps its approval ID", record["approval_id"] == approval_id, record)
        check(
            "queued orders are marked planned",
            all(database.get_order(o["id"])["status"] == "planned" for o in PLAN["orders"]),
        )
        check("manager is told the plan was queued", "queued" in message and plan_id not in message, message)
        check("the key never appears in the message", MANAGER_KEY not in message)

        # 3. A second click does nothing.
        http = FakeHttp([])
        message = telegram_bot.approve_plan(plan_id, http=http)
        check("a replayed click makes no HTTP call", http.calls == [], http.calls)
        check("a replayed click says nothing new started", "already scheduled" in message, message)

    # 4. The controller rejects the plan: failed, and nothing was started.
    with temp_db():
        plan_id = new_plan()
        http = FakeHttp([ok_approve(), FakeResponse(400, {"error": "jobs overlap on M1"})])
        message = telegram_bot.approve_plan(plan_id, http=http)
        check("rejected schedule marks the plan failed", status(plan_id) == "failed")
        check("rejected schedule says nothing was started", "Nothing was started" in message, message)
        check("rejected schedule shows the controller reason", "jobs overlap on M1" in message, message)
        check("rejected schedule never claims success", "✅" not in message, message)
        check(
            "rejected schedule leaves orders active",
            database.get_order("ORD-1")["status"] == "active",
        )
        check(
            "the failure reason is stored",
            "jobs overlap" in database.get_plan_record(plan_id)["error"],
        )

    # 5. The controller is offline.
    with temp_db():
        plan_id = new_plan()
        http = FakeHttp([requests.exceptions.ConnectionError("refused")])
        message = telegram_bot.approve_plan(plan_id, http=http)
        check("offline controller marks the plan failed", status(plan_id) == "failed")
        check("offline controller says nothing was started", "Nothing was started" in message, message)
        check("offline controller stops after one call", len(http.calls) == 1, http.calls)

    # 6. The approval itself is refused (wrong key): /schedule is never called.
    with temp_db():
        plan_id = new_plan()
        http = FakeHttp([FakeResponse(403, {"error": "missing or wrong X-Manager-Key"})])
        message = telegram_bot.approve_plan(plan_id, http=http)
        check("refused approval marks the plan failed", status(plan_id) == "failed")
        check("refused approval never calls /schedule", len(http.calls) == 1, http.calls)
        check("refused approval says nothing was started", "Nothing was started" in message, message)

    # 7. Without MANAGER_KEY the bot refuses before any HTTP call.
    with temp_db():
        plan_id = new_plan()
        os.environ.pop("MANAGER_KEY", None)
        try:
            http = FakeHttp([])
            message = telegram_bot.approve_plan(plan_id, http=http)
        finally:
            os.environ["MANAGER_KEY"] = MANAGER_KEY
        check("missing key makes no HTTP call", http.calls == [], http.calls)
        check("missing key says nothing was started", "Nothing was started" in message, message)

    # 7b. A plan whose orders changed afterwards is refused, not run.
    for label, change in (
        ("edited units", lambda: database.update_order("ORD-1", units=999)),
        ("an edited deadline", lambda: database.update_order("ORD-2", deadline="2026-12-17T15:00")),
        ("a cancelled order", lambda: database.update_order_status("ORD-1", "cancelled")),
    ):
        with temp_db():
            plan_id = new_plan()
            change()
            http = FakeHttp([])
            message = telegram_bot.approve_plan(plan_id, http=http)
            check(f"a plan with {label} makes no HTTP call", http.calls == [], http.calls)
            check(f"a plan with {label} is marked failed", status(plan_id) == "failed")
            check(
                f"a plan with {label} asks for a new plan",
                "new plan" in message and "Nothing was started" in message,
                message,
            )

    # 8. Reject never calls the controller.
    with temp_db():
        plan_id = new_plan()
        message = telegram_bot.reject_plan(plan_id)
        check("reject marks the plan rejected", status(plan_id) == "rejected")
        check("reject says no machines started", "No machines were started" in message, message)
        http = FakeHttp([])
        message = telegram_bot.approve_plan(plan_id, http=http)
        check("a rejected plan cannot be approved later", http.calls == [], message)

    # 9. Unknown plans are refused.
    with temp_db():
        http = FakeHttp([])
        message = telegram_bot.approve_plan("PLAN-ffffffff", http=http)
        check("unknown plan makes no HTTP call", http.calls == [], http.calls)
        check("unknown plan says nothing was started", "Nothing was started" in message, message)

    # 10. Only the configured manager may press the buttons.
    with temp_db():
        plan_id = new_plan()
        os.environ["MANAGER_USER_ID"] = "111"
        try:
            check("the configured manager is allowed", telegram_bot.is_manager(111))
            check("another user is not", not telegram_bot.is_manager(222))
            query = FakeQuery(f"approve:{plan_id}")
            asyncio.run(telegram_bot.handle_decision(FakeUpdate(222, query=query), None))
        finally:
            os.environ.pop("MANAGER_USER_ID", None)
        check("the button press is acknowledged", query.answered)
        check("a non-manager is refused", "Only the factory manager" in query.edited[-1], query.edited)
        check("a non-manager leaves the plan pending", status(plan_id) == "pending_approval")

    # 11. The message handler shows the agent reply and a card with buttons.
    with temp_db():
        plan_id = new_plan()
        original = telegram_bot.ask_agent
        telegram_bot.ask_agent = lambda user_id, text: {
            "reply": "**Here** is the plan.",
            "pending_plan_id": plan_id,
        }
        try:
            message = FakeMessage("Plan all active orders")
            asyncio.run(telegram_bot.handle_message(FakeUpdate(1, message=message), None))
        finally:
            telegram_bot.ask_agent = original
        check("a working notice is sent first", message.sent[0]["text"] in telegram_bot.WORKING_TEXT.values(), message.sent)
        check("the working notice is removed once the agent answers", message.sent[0].get("deleted") is True, message.sent)
        check("the agent reply follows", message.sent[1]["text"].startswith("Here is the plan."), message.sent)
        check("the first reply of a conversation carries the dashboard link",
              "/dashboard" in message.sent[1]["text"], message.sent)
        check("a plan card follows", "Proposed plan" in message.sent[2]["text"] or "خطة مقترحة" in message.sent[2]["text"], message.sent)
        check("the card has Approve/Reject buttons", message.sent[2]["reply_markup"] is not None)
        check("showing the card does not approve anything", status(plan_id) == "pending_approval")


    # 11b. Reject asks why, and the reason goes to the agent for a new plan.
    with temp_db():
        plan_id = new_plan()
        query = FakeQuery(f"reject:{plan_id}")
        asyncio.run(telegram_bot.handle_decision(FakeUpdate(1, query=query), None))
        check("reject marks the plan rejected (button)", status(plan_id) == "rejected")
        asked = query.message.sent[-1]
        buttons = [b.callback_data for row in asked["reply_markup"].inline_keyboard for b in row]
        check("the bot asks why with reason buttons",
              buttons == [f"why:{plan_id}:{c}" for c in ("deadline", "start", "change", "other")], buttons)
        seen = []
        original = telegram_bot.ask_agent
        telegram_bot.ask_agent = lambda user_id, text: seen.append(text) or {"reply": "New plan."}
        try:
            why = FakeQuery(f"why:{plan_id}:deadline")
            asyncio.run(telegram_bot.handle_decision(FakeUpdate(1, query=why), None))

            class Ctx:
                user_data: dict = {}

            ctx = Ctx()
            other = FakeQuery(f"why:{plan_id}:other")
            asyncio.run(telegram_bot.handle_decision(FakeUpdate(1, query=other), ctx))
            typed = FakeMessage("the customer moved the date")
            asyncio.run(telegram_bot.handle_message(FakeUpdate(1, message=typed), ctx))
        finally:
            telegram_bot.ask_agent = original
        check("a reason button sends the reason to the agent",
              seen and seen[0].startswith(f"[Plan {plan_id} was rejected. Reason: a delivery deadline"), seen)
        check("the agent's answer is shown", any(m["text"].startswith("New plan.") for m in why.message.sent), why.message.sent)
        check("'another reason' asks the manager to write it", other.edited and "✍️" in other.edited[-1], other.edited)
        check("the written reason reaches the agent",
              len(seen) == 2 and "the customer moved the date" in seen[1], seen)

    # 11c. A report the agent wrote is sent as a file.
    with temp_db(), tempfile.TemporaryDirectory() as folder:
        pdf = Path(folder) / "monthly-2026-12.pdf"
        pdf.write_bytes(b"%PDF-1.4 test")
        original = telegram_bot.ask_agent
        telegram_bot.ask_agent = lambda user_id, text: {"reply": "Report attached.", "files": [str(pdf)]}
        try:
            message = FakeMessage("monthly report")
            asyncio.run(telegram_bot.handle_message(FakeUpdate(1, message=message), None))
        finally:
            telegram_bot.ask_agent = original
        check("the report PDF is sent as a file",
              any(m.get("document") == "monthly-2026-12.pdf" and m["size"] > 0 for m in message.sent), message.sent)

    # 12. An agent failure is reported honestly.
    def broken(user_id, text):
        raise RuntimeError("ANTHROPIC_API_KEY is missing")

    original = telegram_bot.ask_agent
    telegram_bot.ask_agent = broken
    try:
        message = FakeMessage("Plan all active orders")
        asyncio.run(telegram_bot.handle_message(FakeUpdate(1, message=message), None))
    finally:
        telegram_bot.ask_agent = original
    check("an agent failure sends the notice and one error", len(message.sent) == 2, message.sent)
    check("an agent failure says nothing was scheduled", "Nothing was scheduled" in message.sent[1]["text"], message.sent)

    # 12b. The welcome message explains priorities.
    message = FakeMessage("/start")
    asyncio.run(telegram_bot.start(FakeUpdate(1, message=message), None))
    welcome = message.sent[0]["text"] if message.sent else ""
    check(
        "the welcome message explains the priority levels",
        "1 = مستعجل" in welcome and "2 = عادي" in welcome and "3 = بيستنى" in welcome,
        welcome,
    )
    check("the welcome message says nothing starts without approval", "ما بيشتغل شي لحد ما تكبس موافقة" in welcome, welcome)
    check("the welcome message carries the dashboard link", "/dashboard" in welcome, welcome)
    english = telegram_bot.welcome_text("en")
    check("the English welcome explains priorities and approval",
          "1 = urgent" in english and "Nothing starts until you press Approve" in english, english)

    # 13. A send that hits a network error is retried, and gives up cleanly.
    from telegram.error import NetworkError, TimedOut

    attempts = []

    async def flaky():
        attempts.append(1)
        if len(attempts) < 3:
            raise TimedOut("slow internet")
        return "delivered"

    result = asyncio.run(telegram_bot.send_with_retry(flaky, delay=0))
    check("a timed-out send is retried until it works", result == "delivered" and len(attempts) == 3, attempts)

    attempts.clear()

    async def offline():
        attempts.append(1)
        raise NetworkError("getaddrinfo failed")

    result = asyncio.run(telegram_bot.send_with_retry(offline, attempts=2, delay=0))
    check("a send gives up after the last attempt without crashing", result is None and len(attempts) == 2, attempts)

    # 14. A lost reply does not lose the plan: it stays pending.
    with temp_db():
        plan_id = new_plan()
        original = telegram_bot.ask_agent
        telegram_bot.ask_agent = lambda user_id, text: {"reply": "Here is the plan.", "pending_plan_id": plan_id}
        previous_delay = telegram_bot.RETRY_DELAY
        telegram_bot.RETRY_DELAY = 0

        class OfflineMessage(FakeMessage):
            async def reply_text(self, text, reply_markup=None):
                raise NetworkError("getaddrinfo failed")

        try:
            asyncio.run(telegram_bot.handle_message(FakeUpdate(1, message=OfflineMessage("Plan")), None))
            crashed = False
        except Exception:
            crashed = True
        finally:
            telegram_bot.ask_agent = original
            telegram_bot.RETRY_DELAY = previous_delay
        check("an offline chat does not crash the handler", crashed is False)
        check("the undelivered plan stays pending", status(plan_id) == "pending_approval")

    # 15. The error handler logs network errors and tells the manager otherwise.
    class Context:
        def __init__(self, error):
            self.error = error

    message = FakeMessage("hi")
    asyncio.run(telegram_bot.on_error(FakeUpdate(1, message=message), Context(NetworkError("down"))))
    check("a network error is only logged", message.sent == [], message.sent)

    class UpdateWithMessage(FakeUpdate):
        @property
        def effective_message(self):
            return self.message

    asyncio.run(telegram_bot.on_error(UpdateWithMessage(1, message=message), Context(ValueError("boom"))))
    check(
        "another error tells the manager nothing was started",
        message.sent and "ما بلشت ولا آلة" in message.sent[-1]["text"],
        message.sent,
    )
    asyncio.run(telegram_bot.on_error(None, Context(ValueError("no update"))))
    check("an error without an update does not crash", True)

    # 16. The approval card shows the option, the shift, and the risks.
    import approval

    card_plan = dict(PLAN, option_description="An order may be split across two machines.",
                     shift="extended 05:00-22:00")
    card = approval.format_plan_card("PLAN-card", card_plan)
    check("the card shows the chosen option", "split across two machines" in card, card)
    check("the card shows the extended shift in AM/PM", "extended 5:00 AM – 10:00 PM" in card, card)
    check("the card lists risks", "Risks:" in card and "extended shift" in card, card)

    # 17. Approving a replacement withdraws the old plan's unstarted jobs and
    #     marks the old plan replaced.
    with temp_db():
        old_id = new_plan()
        database.set_plan_status(old_id, "scheduled", approval_id="APR-old")
        for order in PLAN["orders"]:
            database.update_order_status(order["id"], "planned")
        replacement = dict(PLAN, replaces_plan_id=old_id)
        new_id = database.create_plan(replacement)
        http = FakeHttp([
            ok_approve(),
            FakeResponse(200, {"scheduled": True, "clock": "2026-12-16T08:00", "cancelled_jobs": 2}),
        ])
        message = approval.approve_plan(new_id, http=http)
        check("the replacement is scheduled", status(new_id) == "scheduled", message)
        check("the old plan is marked replaced", status(old_id) == "replaced", status(old_id))
        check(
            "the exact replacement plan is sent with replaces_plan_id",
            http.calls[1]["json"]["plan"]["replaces_plan_id"] == old_id,
            http.calls[1]["json"],
        )
        check("the manager is told how many jobs were withdrawn", "2 unstarted job(s)" in message, message)

        stale = database.create_plan(dict(PLAN, replaces_plan_id=old_id))
        refused = approval.approve_plan(stale, http=FakeHttp([]))
        check(
            "a plan that replaces a no-longer-queued plan is refused",
            status(stale) == "failed" and "no longer queued" in refused,
            refused,
        )

    # 18. The monitor sends a comparison notice only: no card, no buttons.
    class FakeBot:
        def __init__(self):
            self.sent = []

        async def send_message(self, chat_id, text, reply_markup=None):
            self.sent.append({"chat_id": chat_id, "text": text, "reply_markup": reply_markup})

    with temp_db():
        report = {"plan_id": "PLAN-old"}
        original = telegram_bot.monitor_approved_plans
        original_write = telegram_bot.write_notice
        telegram_bot.monitor_approved_plans = lambda context, alerted: [
            {"kind": "forecast_notice", "plan_id": "PLAN-old", "report": report, "draft_id": "DRAFT-x",
             "message": "fallback", "proposed_plan_id": None}
        ]
        written = []
        telegram_bot.write_notice = lambda chat_id, rep: written.append((chat_id, rep)) or (
            "The solar forecast changed for approved plan PLAN-old.\nAsk me to propose it if you want the plan card."
        )
        try:
            bot = FakeBot()
            count = asyncio.run(telegram_bot.run_monitor_once(bot, 42, set()))
        finally:
            telegram_bot.monitor_approved_plans = original
            telegram_bot.write_notice = original_write
        check("one notice is sent", count == 1 and len(bot.sent) == 1, bot.sent)
        check("the notice is worded from the computed report", written == [(42, report)], written)
        check("the notice has no Approve/Reject buttons", bot.sent[0]["reply_markup"] is None, bot.sent)
        check("no plan is pending after the notice", database.list_plans(["pending_approval"]) == [])

    # 19. Draft buttons: Approve creates the plan, Reject changes nothing.
    keyboard = telegram_bot.decision_keyboard("DRAFT-abc", draft=True)
    data = [button.callback_data for button in keyboard.inline_keyboard[0]]
    check("draft cards carry draft buttons", data == ["approve_draft:DRAFT-abc", "reject_draft:DRAFT-abc"], data)

    # 20. Dashboard changes reach the manager within seconds, and the
    #     alerts become part of the conversation.
    with temp_db():
        responses = [
            {"revision": 3, "changes": []},
            {"revision": 4, "changes": [{"revision": 4, "kind": "weather", "detail": "weather event EV-1 added",
                                         "action": "add", "at": "2026-12-16T08:00", "percent": 30,
                                         "start": "2026-12-16T09:00", "end": "2026-12-16T18:00"}]},
            {"revision": 4, "changes": []},
        ]

        class FakeContext:
            factory_url = "http://factory.test"

            def get_json(self, url, timeout=10.0):
                return responses.pop(0)

        original_context = telegram_bot.AgentContext
        original_react = telegram_bot.react_to_changes
        original_notices = telegram_bot.notices.collect, telegram_bot.notices.prime
        telegram_bot.notices.collect = lambda context, state, lang, changes=None: []
        telegram_bot.notices.prime = lambda context, state: None
        reacted = []
        telegram_bot.AgentContext = FakeContext
        telegram_bot.react_to_changes = lambda changes, context, alerted, lang: reacted.append(changes) or [
            {"plan_id": None, "message": "🔄 Factory change: factory reset to 2026-12-16T08:00 (EV-1 cleared).", "proposed_plan_id": None}
        ]
        try:
            bot = FakeBot()
            state: dict = {}
            first = asyncio.run(telegram_bot.check_changes_once(bot, 42, state, set()))
            second = asyncio.run(telegram_bot.check_changes_once(bot, 42, state, set()))
            third = asyncio.run(telegram_bot.check_changes_once(bot, 42, state, set()))
        finally:
            telegram_bot.AgentContext = original_context
            telegram_bot.react_to_changes = original_react
            telegram_bot.notices.collect, telegram_bot.notices.prime = original_notices
        check("changes from before the bot started are not reported", first == 0 and state["revision"] >= 3)
        check("a new dashboard change is reported", second == 2 and "EV-1" in bot.sent[1]["text"], bot.sent)
        check("the weather change itself is told first", "تغيّر الطقس فجأة" in bot.sent[0]["text"], bot.sent)
        check("nothing new, nothing sent", third == 0 and len(bot.sent) == 2 and len(reacted) == 1, bot.sent)
        check("the alert is remembered in the chat",
              database.get_chat_history(42)[-1]["text"].startswith("🔄 Factory change"))


if __name__ == "__main__":
    # The whole run uses a temporary database, so no test can ever write to
    # the real data/solarflow.db (some tests call the agent without temp_db).
    with tempfile.TemporaryDirectory() as run_directory:
        os.environ["SOLARFLOW_DB"] = str(Path(run_directory) / "run.db")
        database.init_db()
        main()
