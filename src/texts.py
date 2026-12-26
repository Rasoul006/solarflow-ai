"""Fixed texts the manager sees, in Arabic and English, and how times are shown.

The agent answers in the manager's language by itself. The cards and
messages that Python writes (plan cards, approvals, rejection reasons) use
this module, so they follow the manager's language too. Times are shown in
the 12-hour clock with AM/PM; inside the code and the database they stay
ISO 24-hour (2026-12-16T13:00).
"""

from __future__ import annotations

import os
import re
from datetime import datetime

ARABIC_LETTERS = re.compile(r"[\u0600-\u06FF]")

AR_MONTHS = ("كانون الثاني", "شباط", "آذار", "نيسان", "أيار", "حزيران", "تموز",
             "آب", "أيلول", "تشرين الأول", "تشرين الثاني", "كانون الأول")
AR_DAYS = ("الاثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت", "الأحد")
EN_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
EN_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def is_arabic(text: str | None) -> bool:
    return bool(text) and bool(ARABIC_LETTERS.search(text))


def default_language() -> str:
    value = os.getenv("BOT_LANGUAGE", "ar").strip().lower()
    return "en" if value.startswith("en") else "ar"


def language_of(text: str | None, fallback: str | None = None) -> str:
    """"ar" when the text has Arabic letters, "en" when it has only Latin ones."""
    if is_arabic(text):
        return "ar"
    if text and re.search(r"[A-Za-z]", text):
        return "en"
    return fallback or default_language()


def manager_language(user_id: int) -> str:
    """The language of the manager's latest message, else the default."""
    try:
        import database

        for message in reversed(database.get_chat_history(user_id, limit=20, idle_hours=24 * 30)):
            if message.get("role") == "user":
                return language_of(message.get("text"))
    except Exception:
        pass
    return default_language()


def _moment(value) -> datetime | None:
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def clock(value, lang: str = "en") -> str:
    """13:00 -> "1:00 PM" (Arabic: "1:00 م")."""
    moment = _moment(value)
    if moment is None:
        return str(value)
    hour = moment.hour % 12 or 12
    if lang == "ar":
        return f"{hour}:{moment.minute:02d} {'ص' if moment.hour < 12 else 'م'}"
    return f"{hour}:{moment.minute:02d} {'AM' if moment.hour < 12 else 'PM'}"


def when(value, lang: str = "en") -> str:
    """2026-12-16T13:00 -> "Wed 16 Dec, 1:00 PM" (Arabic: "الأربعاء 16 كانون الأول، 1:00 م")."""
    moment = _moment(value)
    if moment is None:
        return str(value)
    if lang == "ar":
        return f"{AR_DAYS[moment.weekday()]} {moment.day} {AR_MONTHS[moment.month - 1]}، {clock(moment, lang)}"
    return f"{EN_DAYS[moment.weekday()]} {moment.day} {EN_MONTHS[moment.month - 1]}, {clock(moment, lang)}"


def short(value, lang: str = "en") -> str:
    """A compact time for tables: "16/12 1:00 PM" (Arabic "16/12 1:00 م")."""
    moment = _moment(value)
    if moment is None:
        return str(value) if value else "-"
    return f"{moment.day}/{moment.month} {clock(moment, lang)}"


def short_span(start, end, lang: str = "en") -> str:
    first, last = _moment(start), _moment(end)
    if first is None or last is None:
        return f"{start}–{end}"
    if first.date() == last.date():
        return f"{first.day}/{first.month} {clock(first, lang)} – {clock(last, lang)}"
    return f"{short(first, lang)} – {short(last, lang)}"


def span(start, end, lang: str = "en") -> str:
    """A job's time: "Wed 16 Dec, 9:00 AM–1:00 PM"."""
    first, last = _moment(start), _moment(end)
    if first is None or last is None:
        return f"{start}–{end}"
    if first.date() == last.date():
        return f"{when(first, lang)}–{clock(last, lang)}"
    return f"{when(first, lang)} – {when(last, lang)}"


# Why the manager rejected a plan. The agent gets a sentence it can act on.
REJECT_REASONS = {
    "deadline": {
        "ar": "📅 الموعد ثابت وما بينأجل",
        "en": "📅 The deadline is fixed",
        "agent": "a delivery deadline is fixed and cannot move, so no order may be delivered late",
    },
    "start": {
        "ar": "⏰ لازم يبلش بوقت معين",
        "en": "⏰ It must start at a set time",
        "agent": "an order must start at a specific time (or not before it)",
    },
    "change": {
        "ar": "⚡ صار تغيير مفاجئ",
        "en": "⚡ Something changed",
        "agent": "something changed suddenly (an order's details, a machine, or the situation)",
    },
    "other": {
        "ar": "✍️ سبب تاني",
        "en": "✍️ Another reason",
        "agent": "another reason",
    },
}

REASON_QUESTION = {
    "ar": "ليش رفضت الخطة؟ اختار السبب وبقترح عليك خطة جديدة بتراعيه:",
    "en": "Why did you reject the plan? Pick a reason and I will propose a new plan that respects it:",
}
REASON_ASK_TEXT = {
    "ar": "✍️ اكتبلي السبب برسالة، وبقترح خطة جديدة بتراعيه.",
    "en": "✍️ Write the reason in a message and I will propose a new plan that respects it.",
}


def reason_for_agent(plan_id: str, code: str, lang: str, free_text: str | None = None) -> str:
    """The message the agent receives after a rejection with a reason."""
    reason = REJECT_REASONS.get(code, REJECT_REASONS["other"])
    detail = f' The manager wrote: "{free_text.strip()}"' if free_text and free_text.strip() else ""
    words = REJECT_REASONS.get(code, REJECT_REASONS["other"])[lang]
    said = free_text.strip() if free_text and free_text.strip() else words
    return (
        f"[Plan {plan_id} was rejected. Reason: {reason['agent']}.{detail}] {said}"
    )


# The planning options, as the Arabic plan card describes them.
OPTION_TEXT = {
    "solarflow": {"ar": "الخطة الأساسية: كل طلب على آلة وحدة والأولوية للشمس؛ اللي ما بيلحق موعده بيطلع من الخطة."},
    "split_two_machines": {"ar": "الطلب ممكن ينقسم على آلتين بنفس الوقت، فبيخلص أبكر أو بياخد شمس أكتر."},
    "priority_first": {"ar": "الطلبات الأهم بتاخد الوقت أول؛ الأقل أهمية بتتأخر إذا لزم."},
    "extended_shift": {"ar": "الدوام بيتمدد لساعات المصنع الإضافية قبل وبعد الدوام العادي."},
    "deliver_late": {"ar": "كل الطلبات التانية عالموعد؛ اللي ما بيلحق بيتسلّم بأقرب وقت بعد موعده."},
    "baseline": {"ar": "الطريقة التقليدية: الأقرب موعداً أولاً، بدون مراعاة الشمس."},
}

# How priorities work, for the welcome message and the terminal help.
PRIORITY_GUIDE = {
    "ar": (
        "أولوية الطلب (1 أو 2 أو 3؛ الرقم الأصغر أهم):\n"
        "• 1 = مستعجل\n"
        "• 2 = عادي\n"
        "• 3 = بيستنى\n"
        "الخطة بتمشي حسب المواعيد أولاً. الأولوية بتقرر مين أول إذا طلبين إلهم نفس الموعد."
    ),
}

WELCOME = {
    "ar": (
        "👋 أهلاً! أنا SolarFlow AI، مخطط الإنتاج بالمصنع على حسب الطاقة الشمسية.\n"
        "احكيلي بالعربي أو بالإنجليزي، مثلاً:\n"
        "• شو الطلبات اللي عنا؟\n"
        "• ضيف طلب أبو محمد: 300 وحدة لبكرة الساعة 4 العصر، أولوية 2\n"
        "• اعمل خطة لكل الطلبات\n"
        "• وين صار طلب أبو محمد؟\n\n"
        "{priorities}\n\n"
        "أنا بس بقترح خطط. ما بيشتغل شي لحد ما تكبس موافقة.\n"
        "بتذكر آخر رسائلنا؛ /new بيبلش محادثة جديدة."
    ),
    "en": (
        "👋 Hi! I'm SolarFlow AI, the factory's solar-aware production planner.\n"
        "Ask me in plain English or Arabic, for example:\n"
        "• What orders are active?\n"
        "• Add an order for Abu Mohammad: 300 units by tomorrow 4 PM, priority 2\n"
        "• Plan all active orders\n"
        "• Where is Abu Mohammad's order?\n\n"
        "{priorities}\n\n"
        "I only propose plans. Nothing starts until you press Approve.\n"
        "I remember our last messages; /new starts a fresh conversation."
    ),
}

DASHBOARD_LINE = {
    "ar": "📊 لوحة المصنع: {url}",
    "en": "📊 Factory dashboard: {url}",
}


# Short messages of the Telegram bot itself.
BOT_TEXT = {
    "new_chat": {"ar": "🆕 محادثة جديدة. نسيت الرسائل اللي قبل، والطلبات والخطط بمحلها.",
                 "en": "🆕 New conversation. Earlier messages are forgotten; orders and plans stay."},
    "queued": {"ar": "⏳ وصلتني. بخلص الرسالة اللي قبلها وببلش فيها.",
               "en": "⏳ Got it. I will start on it after your previous message."},
    "text_only": {"ar": "✍️ بفهم الرسائل المكتوبة بس. اكتبلي ياها كتابة.",
                  "en": "✍️ I only understand written messages. Please type it."},
    "error": {"ar": "⚠️ صار خطأ وأنا عم اشتغل على هالرسالة، وما بلشت ولا آلة. جرب ابعتها مرة تانية.",
              "en": "⚠️ Something went wrong while handling that message. Nothing was started. Please try again."},
    "two_copies": {
        "ar": "⚠️ في نسخة تانية من البوت شغالة على نفس التوكن. رسائلك بتروح مرة لهون ومرة لهنيك، "
              "فبيبين إني نسيت الطلبات. سكّر النسخة التانية (غالباً على لابتوب).",
        "en": "⚠️ Another copy of this bot is running with the same token. Your messages reach only one of "
              "them, so orders can seem forgotten. Close the other copy (usually on a laptop).",
    },
}

# Written approval of the plan card just shown. Plain "yes" is not here: it
# may answer a question of the agent.
APPROVE_WORDS = frozenset({"موافق", "موافقة", "موافقه", "اعتمد", "اعتمدها", "approve", "approved"})


def is_approval(text: str) -> bool:
    return text.strip().strip(".!،✅ ").lower() in APPROVE_WORDS


def dashboard_url() -> str:
    """The dashboard link for the manager (DASHBOARD_URL, else the factory's /dashboard)."""
    import os

    url = os.getenv("DASHBOARD_URL", "").strip()
    if url:
        return url
    return os.getenv("FACTORY_URL", "http://127.0.0.1:5000").rstrip("/") + "/dashboard"
