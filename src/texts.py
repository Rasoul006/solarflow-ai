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
