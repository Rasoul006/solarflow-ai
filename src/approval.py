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
import texts

DEFAULT_FACTORY_URL = "http://127.0.0.1:5000"
HTTP_TIMEOUT = 10.0
MESSAGE_LIMIT = 4000  # Telegram allows 4096 characters per message.
MAX_CARD_LINES = 8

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


def hm(value: str, lang: str = "en") -> str:
    """2026-12-16T10:00 -> "16/12 10:00 AM" for compact cards (12-hour clock)."""
    return texts.short(value, lang) if isinstance(value, str) else str(value)


# Every line the manager reads on a card or after a decision, in both
# languages. Numbers are filled in from the stored plan.
W = {
    "title": {"ar": "📋 خطة مقترحة", "en": "📋 Proposed plan"},
    "draft_title": {
        "ar": "📋 خطة بديلة مقترحة: ما بيتغير شي لحد ما تكبس موافقة",
        "en": "📋 Proposed replacement: nothing changes until you press Approve",
    },
    "replaces": {
        "ar": "♻️ بتحل محل الشغل اللي ما بلش من الخطة الحالية.",
        "en": "♻️ Replaces the work of the current plan that has not started.",
    },
    "cancels": {"ar": "🗑 بتلغي {names} بعد الموافقة.", "en": "🗑 Cancels {noun} {names} after approval."},
    "changes": {"ar": "✏️ بتعدّل {name} بعد الموافقة: {moved}", "en": "✏️ Changes order {name} after approval: {moved}"},
    "shift": {"ar": "🕔 دوام ممدد: {hours}", "en": "🕔 Shift: extended {hours}"},
    "counts": {
        "ar": "الطلبات: {orders} | الشغلات: {jobs} | الآلات: {machines}",
        "en": "Orders: {orders} | Jobs: {jobs} | Machines: {machines}",
    },
    "energy": {"ar": "☀️ شمسي: {solar} kWh | 🔌 شبكة: {grid} kWh", "en": "☀️ Solar: {solar} kWh | 🔌 Grid: {grid} kWh"},
    "cost": {"ar": "💰 التكلفة: {cost} دينار | 🌍 CO₂: {co2} كغ", "en": "💰 Cost: {cost} JOD | 🌍 CO₂: {co2} kg"},
    "timing": {"ar": "⏱ عالموعد: {on} | متأخر: {late}", "en": "⏱ On time: {on} | Late: {late}"},
    "classes": {
        "ar": "🏷 A شمسي بالكامل: {a} | B بدها شبكة: {b} | C متأخر/ما بيلحق: {c}",
        "en": "🏷 A solar only: {a} | B needs grid: {b} | C late/cannot meet: {c}",
    },
    "saves": {
        "ar": "📉 مقارنة بالطريقة التقليدية: توفير {cost} دينار ({pct}%)، {co2} كغ CO₂، {grid} kWh من الشبكة",
        "en": "📉 vs baseline: saves {cost} JOD ({pct}%), {co2} kg CO₂, {grid} kWh grid",
    },
    "order": {
        "ar": "• {name}{tag}: {units} وحدة، بيخلص {finish} (الموعد {deadline}){late}",
        "en": "• {name}{tag}: {units} units, done {finish} (deadline {deadline}){late}",
    },
    "late": {"ar": " ⚠️ متأخر {h} ساعة", "en": " ⚠️ LATE by {h} h"},
    "more": {"ar": "• … و{n} كمان", "en": "• … and {n} more"},
    "infeasible": {"ar": "⚠️ ما بيلحقوا موعدهم (مش بهالخطة):", "en": "⚠️ Cannot meet deadline (not in this plan):"},
    "infeasible_row": {"ar": "• {name}: ما في وقت كافي قبل موعده{earliest}", "en": "• {name}: {reason}"},
    "earliest": {"ar": "، أبكر ما بيخلص {when}", "en": ""},
    "risks": {"ar": "مخاطر:", "en": "Risks:"},
    "risk_late": {
        "ar": "{n} طلب رح يتسلّم متأخر؛ موعد الزبون ما بيتغير ولازم يتبلّغ.",
        "en": "{n} order(s) would be delivered late; the customer's deadline is not changed and the customer must be told.",
    },
    "risk_left_out": {"ar": "{n} طلب مش داخل بهالخطة.", "en": "{n} order(s) are left out of this plan."},
    "risk_shift": {"ar": "بدها عمال للدوام الممدد.", "en": "Needs staff for the extended shift."},
    "risk_grid": {
        "ar": "أغلب الطاقة من الشبكة؛ التكلفة بتعتمد عالتعرفة.",
        "en": "Most energy comes from the grid; cost depends on the tariff.",
    },
    "risk_cloud": {
        "ar": "إذا صار غيم أكتر من المتوقع بتقل الشمس وبيزيد سحب الشبكة.",
        "en": "Cloudier weather than forecast lowers solar and raises grid use.",
    },
    "weather": {"ar": "🌦 الخطة محسوبة على آخر تحديث للطقس.", "en": "🌦 {note}"},
    "solar_warning": {
        "ar": "⚠️ ما قدرنا نجيب توقعات الشمس لـ {dates}؛ انحسبت هالأيام بدون شمس.",
        "en": "⚠️ {text}",
    },
    "units": {"ar": "الكمية", "en": "units"},
    "deadline": {"ar": "الموعد", "en": "deadline"},
    "priority": {"ar": "الأولوية", "en": "priority"},
    "earliest_start": {"ar": "أبكر بداية", "en": "earliest start"},
    "fixed_start": {"ar": "يبلش", "en": "fixed start"},
    "none": {"ar": "بدون", "en": "none"},
    # Decisions
    "not_found": {"ar": "⚠️ ما لقيت هالخطة. ما اشتغل شي.", "en": "⚠️ That plan was not found. Nothing was started."},
    "already": {
        "ar": "ℹ️ هالخطة {status} من قبل. ما اشتغل شي جديد.",
        "en": "ℹ️ This plan is already {status}. Nothing new was started.",
    },
    "already_reject": {
        "ar": "ℹ️ هالخطة {status} من قبل. ما تغيّر شي.",
        "en": "ℹ️ This plan is already {status}. Nothing changed.",
    },
    "failed": {
        "ar": "⚠️ الخطة ما انضافت للمصنع.\nالسبب: {reason}\nما اشتغل شي.",
        "en": "⚠️ The plan was NOT scheduled.\nReason: {reason}\nNothing was started.",
    },
    "approved": {
        "ar": "✅ تمت الموافقة والخطة صارت بدور المصنع.",
        "en": "✅ Plan approved and queued by the factory controller.",
    },
    "withdrawn": {
        "ar": "♻️ انسحبت {n} شغلة ما كانت بلشت من الخطة القديمة.",
        "en": "♻️ {n} unstarted job(s) of the old plan were withdrawn.",
    },
    "cancelled_order": {"ar": "📝 انلغى طلب {name}.", "en": "📝 Order {name} cancelled."},
    "updated_order": {"ar": "📝 انعدّل طلب {name}.", "en": "📝 Order {name} updated."},
    "no_plan": {
        "ar": "⚠️ طلب {name} ما دخل بهالخطة ورجع بدون خطة.",
        "en": "⚠️ Order {name} did not fit this plan and has no plan now.",
    },
    "queued": {"ar": "{n} شغلة بالدور:", "en": "{n} job(s) queued:"},
    "job": {"ar": "• {machine}: {name} — {units} وحدة، {time}", "en": "• {machine}: {name} — {units} units, {time}"},
    "starts": {
        "ar": "كل آلة بتبلش بوقتها، ورح خبرك لما يخلص كل طلب.",
        "en": "Each machine starts at its time; I will tell you when each order is done.",
    },
    "rejected": {"ar": "❌ انرفضت الخطة. ما اشتغلت ولا آلة.", "en": "❌ Plan rejected. No machines were started."},
    "draft_not_found": {"ar": "⚠️ ما لقيت هالخطة البديلة. ما اشتغل شي.", "en": "⚠️ That proposal was not found. Nothing was started."},
    "draft_already": {
        "ar": "ℹ️ هالخطة البديلة {status} من قبل. ما تغيّر شي.",
        "en": "ℹ️ This proposal is already {status}. Nothing changed.",
    },
    "draft_unchecked": {
        "ar": "⚠️ ما قدرت أتأكد من آخر توقعات الشمس، فما وافقت. ما اشتغل شي؛ جرّب كمان مرة.",
        "en": "⚠️ The latest forecast could not be checked ({error}), so it was not approved. Nothing was started; try again.",
    },
    "draft_expired": {
        "ar": "⚠️ توقعات الشمس تغيّرت بعد هالاقتراح، فما وافقت. ما اشتغل شي. اطلب مني أقترح من جديد.",
        "en": "⚠️ The solar forecast changed after this proposal was made, so it was not approved. Nothing was started. Ask me to propose it again.",
    },
    "draft_rejected": {
        "ar": "❌ انلغى الاقتراح. ما تغيّر شي بالمصنع والخطة الحالية باقية.",
        "en": "❌ Proposal discarded. Nothing changed in the factory; the approved plan stays.",
    },
}

STATUS_WORDS = {
    "scheduled": {"ar": "موافق عليها", "en": "scheduled"},
    "running": {"ar": "شغالة", "en": "running"},
    "approved": {"ar": "موافق عليها", "en": "approved"},
    "rejected": {"ar": "مرفوضة", "en": "rejected"},
    "failed": {"ar": "فاشلة", "en": "failed"},
    "replaced": {"ar": "مستبدلة", "en": "replaced"},
    "expired": {"ar": "منتهية", "en": "expired"},
    "draft": {"ar": "مسودة", "en": "draft"},
}

# Why an approval failed, in Arabic (the English reason is the stored one).
FAIL_AR = {
    "not_queued": "الخطة اللي بدها تحل محلها ما عادت بالدور؛ اطلب خطة جديدة",
    "orders_changed": "{names} تغيّر بعد ما انعملت الخطة؛ اطلب خطة جديدة",
    "no_key": "مفتاح المدير (MANAGER_KEY) مش مضبوط، فما بقدر أبعت الموافقة",
    "weather": "الطقس تغيّر بعد ما انعملت الخطة؛ اطلب خطة جديدة",
    "offline": "ما قدرت أوصل لنظام المصنع",
    "refused": "نظام المصنع رفض الموافقة ({detail})",
    "rejected_plan": "نظام المصنع رفض الخطة ({detail})",
}


def _w(key: str, lang: str, **values) -> str:
    text = W[key]["ar" if lang == "ar" else "en"]
    return text.format(**values) if values else text


def _status(status: str, lang: str) -> str:
    return STATUS_WORDS.get(status, {}).get("ar" if lang == "ar" else "en", status)


def _hours_label(shift: str, lang: str) -> str:
    """"extended 05:00-22:00" -> "5:00 AM – 10:00 PM"."""
    match = re.search(r"(\d{2}):00-(\d{2}):00", shift or "")
    if not match:
        return shift
    day = "2000-01-01T"
    first = texts.clock(f"{day}{match.group(1)}:00", lang)
    last = texts.clock(f"{day}{int(match.group(2)) % 24:02d}:00", lang)
    return f"{first} – {last}"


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


def format_plan_card(plan_id: str, plan: dict, title: str | None = None, lang: str = "en") -> str:
    """A short approval card in the manager's language. Every number is copied
    from the stored plan; orders show the manager's names and times are 12-hour."""
    totals = plan.get("totals", {})
    jobs = plan.get("jobs", [])
    orders = plan.get("orders", [])
    machines = sorted({job["machine_id"] for job in jobs})
    comma = "، " if lang == "ar" else ", "

    lines = [title or _w("title", lang)]
    changes = plan_changes(plan)
    if plan.get("option_description") and not changes and not plan.get("replaces_plan_id"):
        option = texts.OPTION_TEXT.get(plan.get("option"), {})
        text = option.get(lang) if lang == "ar" else plan["option_description"]
        if text:
            lines.append(f"🔀 {text}")
    if plan.get("replaces_plan_id"):
        lines.append(_w("replaces", lang))
    cancels = [change["order_id"] for change in changes if change["action"] == "cancel"]
    if cancels:
        noun = "order" if len(cancels) == 1 else "orders"
        lines.append(_w("cancels", lang, noun=noun, names=comma.join(order_label(c, plan) for c in cancels)))
    for change in changes:
        if change["action"] == "cancel":
            continue
        moved = []
        for key in ("units", "deadline", "priority", "earliest_start", "fixed_start"):
            before, after = change["before"].get(key), change["after"].get(key)
            if before == after:
                continue
            if key in ("deadline", "earliest_start", "fixed_start"):
                before = hm(before, lang) if before else _w("none", lang)
                after = hm(after, lang) if after else _w("none", lang)
            moved.append(f"{_w(key, lang)} {before} → {after}")
        lines.append(_w("changes", lang, name=order_label(change["order_id"], plan), moved=comma.join(moved)))
    if plan.get("shift"):
        lines.append(_w("shift", lang, hours=_hours_label(plan["shift"], lang)))
    lines += [
        _w("counts", lang, orders=len(orders), jobs=len(jobs), machines=", ".join(machines) or "-"),
        _w("energy", lang, solar=totals.get("solar_kwh", 0), grid=totals.get("grid_kwh", 0)),
        _w("cost", lang, cost=totals.get("cost_jod", 0), co2=totals.get("co2_kg", 0)),
        _w("timing", lang, on=totals.get("on_time", 0), late=totals.get("late", 0)),
    ]
    if "class_a" in totals:
        lines.append(_w("classes", lang, a=totals["class_a"], b=totals["class_b"], c=totals["class_c"]))
    saved = plan.get("comparison", {}).get("saved")
    percent = plan.get("comparison", {}).get("saved_percent", {})
    if saved:
        lines.append(_w(
            "saves", lang, cost=saved["cost_jod"], pct=percent.get("cost_jod", 0),
            co2=saved["co2_kg"], grid=saved["grid_kwh"],
        ))

    if orders:
        lines.append("")
        for order in orders[:MAX_CARD_LINES]:
            tag = f" [{order['energy_class']}]" if order.get("energy_class") else ""
            late = _w("late", lang, h=order["late_hours"]) if order.get("late_hours") else ""
            lines.append(_w(
                "order", lang, name=order_label(order["id"], plan), tag=tag,
                units=order.get("order_units") or order["units"],
                finish=hm(order["finish_at"], lang), deadline=hm(order["deadline"], lang), late=late,
            ))
        if len(orders) > MAX_CARD_LINES:
            lines.append(_w("more", lang, n=len(orders) - MAX_CARD_LINES))

    if plan.get("solar_warning"):
        lines.append("")
        dates = ", ".join(plan.get("solar_unavailable") or []) or "?"
        lines.append(_w("solar_warning", lang, dates=dates, text=plan["solar_warning"]))

    if plan.get("weather_note"):
        lines.append("")
        lines.append(_w("weather", lang, note=plan["weather_note"]))

    infeasible = plan.get("infeasible", [])
    if infeasible:
        lines.append("")
        lines.append(_w("infeasible", lang))
        for item in infeasible[:MAX_CARD_LINES]:
            earliest = (
                _w("earliest", lang, when=hm(item["earliest_finish"], lang))
                if item.get("earliest_finish") else ""
            )
            lines.append(_w(
                "infeasible_row", lang, name=item.get("name") or order_label(item["order_id"], plan),
                reason=item.get("reason", ""), earliest=earliest,
            ))

    risks = plan_risks(plan, lang)
    if risks:
        lines.append("")
        lines.append(_w("risks", lang))
        lines.extend(f"• {risk}" for risk in risks)
    return short("\n".join(lines))


def format_draft_card(draft: dict, lang: str = "en") -> str:
    """The card for a forecast-change draft. It has no plan yet."""
    return format_plan_card(draft["draft_id"], draft["plan"], title=_w("draft_title", lang), lang=lang)


def plan_risks(plan: dict, lang: str = "en") -> list[str]:
    """Plain risks of a plan for the approval card (proposal step 6)."""
    risks = []
    late = [row for row in plan.get("orders", []) if row.get("status") == "late"]
    if late:
        risks.append(_w("risk_late", lang, n=len(late)))
    if plan.get("infeasible"):
        risks.append(_w("risk_left_out", lang, n=len(plan["infeasible"])))
    if plan.get("shift"):
        risks.append(_w("risk_shift", lang))
    totals = plan.get("totals", {})
    energy = float(totals.get("solar_kwh", 0)) + float(totals.get("grid_kwh", 0))
    if energy and float(totals.get("grid_kwh", 0)) / energy >= 0.5:
        risks.append(_w("risk_grid", lang))
    risks.append(_w("risk_cloud", lang))
    return risks


def _controller_error(response: Any) -> str:
    try:
        body = response.json()
    except ValueError:
        body = {}
    message = body.get("error") if isinstance(body, dict) else None
    return f"HTTP {response.status_code}: {message or 'no details'}"


def _plain_arabic(detail: str, plan: dict) -> str:
    """The controller's reason in plain Arabic, with order names."""
    found = re.search(r"job for (\S+) ", detail)
    name = order_label(found.group(1), plan) if found else ""
    if "starts in the past" in detail:
        return f"وقت بداية شغلة من طلب {name} مرق؛ اطلب خطة جديدة"
    stopped = re.search(r"runs while (\S+) is stopped", detail)
    if stopped:
        return f"الآلة {stopped.group(1)} متوقفة بوقت شغلة من طلب {name}؛ اطلب خطة جديدة"
    if "overlap" in detail:
        return "في شغل تاني بالدور بنفس الوقت؛ اطلب خطة جديدة"
    return FAIL_AR["rejected_plan"].format(detail=detail)


def _fail(plan_id: str, reason: str, lang: str = "en", arabic: str | None = None) -> str:
    """Mark the plan failed (the English reason is stored) and tell the manager."""
    database.set_plan_status(plan_id, "failed", error=reason)
    database.log_event("approval_failed", {"plan_id": plan_id, "reason": reason})
    return _w("failed", lang, reason=arabic if lang == "ar" and arabic else reason)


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
            or _start_changed(current, order, plan)
        ):
            changed.append(order["id"])
    return changed


def _start_changed(current: dict, row: dict, plan: dict) -> bool:
    """True when the order's start time was edited after the plan was made."""
    first_job = min((job["start_at"] for job in plan.get("jobs", [])
                     if job["order_id"] == row["id"]), default=None)
    if first_job is None:
        return False
    fixed, earliest = current.get("fixed_start"), current.get("earliest_start")
    if fixed or row.get("fixed_start"):
        return fixed != row.get("fixed_start")
    # An earliest start that the plan respects anyway changes nothing.
    return bool(earliest and first_job < earliest)


def approve_plan(plan_id: str, http: Any = requests, lang: str = "en") -> str:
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
            return _w("not_found", lang)
        if record["status"] != "pending_approval":
            return _w("already", lang, status=_status(record["status"], lang))

        plan = record["plan"]
        replaces = plan.get("replaces_plan_id")
        if replaces:
            old = database.get_plan_record(replaces)
            if old is None or old["status"] not in ("scheduled", "running"):
                return _fail(
                    plan_id,
                    f"plan {replaces} is no longer queued, so it cannot be replaced; "
                    "ask for a new plan",
                    lang, FAIL_AR["not_queued"],
                )
        stale = changed_orders(plan)
        if stale:
            names = [order_label(o, plan) for o in stale]
            return _fail(
                plan_id,
                f"order(s) {', '.join(names)} changed after this plan was made; "
                "ask for a new plan",
                lang, FAIL_AR["orders_changed"].format(names="، ".join(names)),
            )

        key = os.getenv("MANAGER_KEY", "").strip()
        if not key:
            return _fail(plan_id, "MANAGER_KEY is not set, so approvals cannot be sent",
                         lang, FAIL_AR["no_key"])

        base = factory_url()
        if weather_changed(plan, http, base):
            return _fail(
                plan_id,
                "the weather changed after this plan was made; ask for a new plan",
                lang, FAIL_AR["weather"],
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
            return _fail(plan_id, f"factory controller unreachable ({type(error).__name__})",
                         lang, FAIL_AR["offline"])
        if response.status_code != 200:
            detail = _controller_error(response)
            return _fail(plan_id, f"controller refused the approval ({detail})",
                         lang, FAIL_AR["refused"].format(detail=detail))

        database.set_plan_status(plan_id, "approved", approval_id=approval_id)

        try:
            response = http.post(
                f"{base}/schedule",
                json={"approval_id": approval_id, "plan": plan},
                timeout=HTTP_TIMEOUT,
            )
        except requests.exceptions.RequestException as error:
            return _fail(plan_id, f"factory controller unreachable ({type(error).__name__})",
                         lang, FAIL_AR["offline"])
        if response.status_code != 200:
            detail = _controller_error(response)
            return _fail(plan_id, f"controller rejected the plan ({detail})",
                         lang, _plain_arabic(detail, plan))

        try:
            body = response.json()
        except ValueError:
            body = {}
        clock = body.get("clock", "unknown") if isinstance(body, dict) else "unknown"

        withdrawn = body.get("withdrawn") if isinstance(body, dict) else None
        database.set_plan_status(plan_id, "scheduled")
        if replaces:
            database.set_plan_status(replaces, "replaced")
            if isinstance(withdrawn, list):
                # The monthly report counts only what stayed of the old plan.
                database.log_event("plan_jobs_withdrawn", {"plan_id": replaces, "jobs": withdrawn})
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
        unplanned = _release_left_out(plan, withdrawn or []) if replaces else []

    jobs = plan.get("jobs", [])
    lines = [_w("approved", lang)]
    if replaces:
        cancelled = body.get("cancelled_jobs", 0) if isinstance(body, dict) else 0
        lines.append(_w("withdrawn", lang, n=cancelled))
    for change in plan_changes(plan):
        key = "cancelled_order" if change["action"] == "cancel" else "updated_order"
        lines.append(_w(key, lang, name=order_label(change["order_id"], plan)))
    for name in unplanned:
        lines.append(_w("no_plan", lang, name=name))
    lines.append(_w("queued", lang, n=len(jobs)))
    for job in sorted(jobs, key=lambda j: (j["start_at"], j["machine_id"]))[:MAX_CARD_LINES]:
        lines.append(_w(
            "job", lang, machine=job["machine_id"], name=order_label(job["order_id"], plan),
            units=job["units"], time=texts.short_span(job["start_at"], job["end_at"], lang),
        ))
    if len(jobs) > MAX_CARD_LINES:
        lines.append(_w("more", lang, n=len(jobs) - MAX_CARD_LINES))
    lines.append(_w("starts", lang))
    return short("\n".join(lines))


def _release_left_out(plan: dict, withdrawn: list[dict]) -> list[str]:
    """Orders a replacement could not fit: their jobs were withdrawn, so they
    need a plan again. What already started is made; the rest stays to plan.
    Returns their names."""
    names = []
    for item in plan.get("infeasible", []):
        order = database.get_order(item["order_id"])
        if order is None or order["status"] != "planned":
            continue
        left = sum(int(job["units"]) for job in withdrawn if job["order_id"] == order["id"])
        if not left:
            continue  # Nothing of it was withdrawn.
        if left < int(order["units"]):
            database.update_order(order["id"], units=left, allow_planned=True)
        database.update_order_status(order["id"], "active")
        names.append(order["name"])
    return names


def reject_plan(plan_id: str, lang: str = "en") -> str:
    """Mark a pending plan rejected. The controller is never called."""
    with DECISION_LOCK:
        record = database.get_plan_record(plan_id)
        if record is None:
            return _w("not_found", lang)
        if record["status"] != "pending_approval":
            return _w("already_reject", lang, status=_status(record["status"], lang))
        database.set_plan_status(plan_id, "rejected")
    return _w("rejected", lang)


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


def approve_draft(draft_id: str, http: Any = requests, revision: Any = None, lang: str = "en") -> str:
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
            return _w("draft_not_found", lang)
        if draft["status"] != "draft":
            return _w("draft_already", lang, status=_status(draft["status"], lang))
        try:
            current = (revision or _draft_revision)(draft)
        except Exception as error:
            return _w("draft_unchecked", lang, error=type(error).__name__)
        if current != draft["forecast_revision"]:
            database.set_draft_status(draft_id, "expired")
            return _w("draft_expired", lang)
        plan_id = f"PLAN-{uuid.uuid4().hex[:8]}"
        try:
            database.promote_draft(draft_id, plan_id)
        except ValueError as error:
            return f"⚠️ {error}. Nothing was started."
        return approve_plan(plan_id, http=http, lang=lang)


def reject_draft(draft_id: str, lang: str = "en") -> str:
    """Discard a draft. The factory and the approved plan stay unchanged."""
    with DECISION_LOCK:
        draft = database.get_draft(draft_id)
        if draft is None:
            return _w("draft_not_found", lang)
        if draft["status"] != "draft":
            return _w("draft_already", lang, status=_status(draft["status"], lang))
        database.set_draft_status(draft_id, "rejected")
    return _w("draft_rejected", lang)
