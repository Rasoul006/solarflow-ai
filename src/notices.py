"""Messages the bot sends by itself: an order finished, an order at risk,
the morning summary, and machine stops and weather changes recorded on the
dashboard.

Every message is written by Python from the factory's own data (no AI
model), in the manager's language. Nothing here proposes, approves, or
changes a plan: the manager asks the agent for that.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import agent
import database
import texts

T = {
    "done": {
        "ar": "✅ طلب {name} خلص ({units} وحدة) {when}، {timing}.",
        "en": "✅ Order {name} is finished ({units} units) at {when}, {timing}.",
    },
    "before": {"ar": "قبل موعده بـ {h} ساعة", "en": "{h} h before its deadline"},
    "on_deadline": {"ar": "على موعده تماماً", "en": "right on its deadline"},
    "after": {"ar": "متأخر {h} ساعة عن موعده", "en": "{h} h after its deadline"},
    "late_risk": {
        "ar": "⚠️ طلب {name} بخطر يتأخر: متوقع يخلص {finish} وموعده {deadline} (تأخير {h} ساعة). اسألني عن البدائل.",
        "en": "⚠️ Order {name} is at risk: expected to finish {finish}, deadline {deadline} ({h} h late). Ask me for options.",
    },
    "paused_risk": {
        "ar": "⏸ طلب {name} واقف لأن {machine} متوقفة. إذا ما رجعت تشتغل قريباً اطلب مني خطة بديلة.",
        "en": "⏸ Order {name} is waiting because {machine} is stopped. Ask me for a new plan if it will not be back soon.",
    },
    "machine_stopped": {
        "ar": "🛠 {machine} توقفت {until}{reason}.{orders}",
        "en": "🛠 {machine} is stopped {until}{reason}.{orders}",
    },
    "until_repaired": {"ar": "لحد ما تتصلّح", "en": "until it is repaired"},
    "until": {"ar": "لحد {when}", "en": "until {when}"},
    "on_it": {
        "ar": " عليها شغل: {names}. اكتبلي «اعمل خطة بدونها» وبقترح خطة بديلة.",
        "en": " Work on it: {names}. Say \"plan without it\" and I will propose a new plan.",
    },
    "machine_back": {
        "ar": "🔧 {machine} رجعت تشتغل. اسألني «في خطة أحسن هلأ؟» إذا بدك أشيك.",
        "en": "🔧 {machine} works again. Ask me \"is there a better plan now?\" if you want me to check.",
    },
    "weather_down": {
        "ar": "🌥 تغيّر الطقس فجأة! الشمس المتوقعة نزلت لـ {percent}% من التوقع الأصلي، من {start} لـ {end}.",
        "en": "🌥 The weather changed suddenly! Expected solar dropped to {percent}% of the original forecast, from {start} to {end}.",
    },
    "weather_up": {
        "ar": "☀️ تغيّر الطقس فجأة! الشمس المتوقعة طلعت لـ {percent}% من التوقع الأصلي، من {start} لـ {end}.",
        "en": "☀️ The weather changed suddenly! Expected solar rose to {percent}% of the original forecast, from {start} to {end}.",
    },
    "weather_over": {
        "ar": "🌤 تغيّر الطقس من جديد: التغيير اللي كان من {start} لـ {end} انلغى.",
        "en": "🌤 The weather changed again: the change from {start} to {end} no longer applies.",
    },
    "weather_plan": {
        "ar": " عم شيّك على الخطة المعتمدة، وإذا الشغل الباقي بيخسر 10% أو أكثر من شمسه ببعتلك مقارنة.",
        "en": " I am checking the approved plan, and I will send a comparison if the remaining work loses 10% or more of its solar.",
    },
    "morning": {"ar": "☀️ صباح الخير! شغل اليوم {day}:", "en": "☀️ Good morning! Today's work, {day}:"},
    "morning_job": {"ar": "• {machine}: {name} — {units} وحدة، {time}", "en": "• {machine}: {name} — {units} units, {time}"},
    "morning_none": {"ar": "ما في شغل مجدول اليوم.", "en": "No work is scheduled today."},
    "morning_solar": {
        "ar": "🔆 الشمس المتوقعة اليوم: {kwh} kWh (أقوى ساعة {peak}).",
        "en": "🔆 Expected solar today: {kwh} kWh (strongest hour {peak}).",
    },
    "morning_stops": {"ar": "🛠 آلات متوقفة: {machines}.", "en": "🛠 Stopped machines: {machines}."},
    "morning_risks": {"ar": "⚠️ طلبات بخطر تتأخر: {names}.", "en": "⚠️ Orders at risk of being late: {names}."},
    "morning_ok": {"ar": "✅ كل الطلبات ماشية على مواعيدها.", "en": "✅ Every order is on track for its deadline."},
}


def _t(key: str, lang: str, **values) -> str:
    return T[key][lang].format(**values)


def _hours(first: str, last: str) -> int:
    return int((datetime.fromisoformat(last) - datetime.fromisoformat(first)).total_seconds() // 3600)


def _timing(finish: str, deadline: str, lang: str) -> str:
    if finish < deadline:
        return _t("before", lang, h=_hours(finish, deadline))
    if finish == deadline:
        return T["on_deadline"][lang]
    return _t("after", lang, h=_hours(deadline, finish))


def _active_stops(stops: list[dict], clock: str) -> dict[str, dict]:
    return {
        stop["machine_id"]: stop for stop in stops
        if stop["start_at"] <= clock and (stop["end_at"] is None or clock < stop["end_at"])
    }


def _risks(context: agent.AgentContext, clock: str, jobs: list[dict],
           stops: list[dict]) -> list[tuple[str, str, dict]]:
    """(order id, cause, details) for planned orders that may miss their deadline."""
    stopped = _active_stops(stops, clock)
    risks = []
    for order in database.get_orders(["planned"]):
        mine = [job for job in jobs if job["order_id"] == order["id"]]
        if not mine:
            continue
        paused = sorted({job["machine_id"] for job in mine if job["machine_id"] in stopped})
        if paused:
            risks.append((order["id"], "paused", {"order": order, "machine": ", ".join(paused)}))
            continue
        finish = max(agent.job_end(job) for job in mine)
        if finish > order["deadline"]:
            risks.append((order["id"], "late", {"order": order, "finish": finish}))
    return risks


def order_messages(context: agent.AgentContext, state: dict, lang: str) -> list[str]:
    """Finished orders and orders at risk, each told once."""
    messages = []
    for done in agent.sync_finished_orders(context):
        order = database.get_order(done["order_id"]) or {}
        finish = done["finished_at"] or ""
        messages.append(_t(
            "done", lang, name=done["name"], units=order.get("units", ""),
            when=texts.when(finish, lang), timing=_timing(finish, done["deadline"], lang),
        ))
    try:
        clock, jobs = agent._controller_jobs(context)
    except Exception:
        return messages
    stops = agent._downtime(context)
    told = state.setdefault("risks", set())
    for order_id, cause, info in _risks(context, clock, jobs, stops):
        key = f"{order_id}:{cause}:{info.get('finish', info.get('machine'))}"
        if key in told:
            continue
        told.add(key)
        order = info["order"]
        if cause == "paused":
            messages.append(_t("paused_risk", lang, name=order["name"], machine=info["machine"]))
        else:
            messages.append(_t(
                "late_risk", lang, name=order["name"], finish=texts.when(info["finish"], lang),
                deadline=texts.when(order["deadline"], lang), h=_hours(order["deadline"], info["finish"]),
            ))
    return messages


def morning_summary(context: agent.AgentContext, state: dict, lang: str) -> str | None:
    """Once per factory day, when the shift starts: today's work, sun, and risks."""
    try:
        clock, jobs = agent._controller_jobs(context)
        factory = context.get_json(f"{context.factory_url}/config")
    except Exception:
        return None
    if not clock:
        return None
    day = clock[:10]
    start_hour = int(factory.get("work_hours", {}).get("start", 6))
    sent = state.setdefault("mornings", set())
    if "primed" not in state:
        # Starting up mid-day does not send a summary for a day already begun.
        state["primed"] = True
        if int(clock[11:13]) >= start_hour:
            sent.add(day)
    if day in sent or int(clock[11:13]) < start_hour:
        return None
    sent.add(day)

    today = sorted((job for job in jobs if job["start_at"][:10] == day),
                   key=lambda job: (job["start_at"], job["machine_id"]))
    lines = [_t("morning", lang, day=texts.when(f"{day}T00:00", lang).split("،")[0].split(",")[0])]
    if today:
        for job in today:
            lines.append(_t(
                "morning_job", lang, machine=job["machine_id"],
                name=job.get("order_name") or job["order_id"], units=job.get("units"),
                time=f"{texts.clock(job['start_at'], lang)}–{texts.clock(job['end_at'], lang)}",
            ))
    else:
        lines.append(T["morning_none"][lang])
    try:
        forecast = agent.tool_get_solar_forecast({"date": day}, context)
        hours = forecast.get("hours", [])
        total = round(sum(float(h["solar_kw"]) for h in hours), 1)
        peak = max(hours, key=lambda h: float(h["solar_kw"])) if hours else None
        if total > 0 and peak:
            lines.append(_t("morning_solar", lang, kwh=total, peak=texts.clock(peak["time"], lang)))
    except Exception:
        pass
    stops = agent._downtime(context)
    stopped = _active_stops(stops, clock)
    if stopped:
        lines.append(_t("morning_stops", lang, machines=", ".join(sorted(stopped))))
    risks = _risks(context, clock, jobs, stops)
    if risks:
        names = ", ".join(sorted({info["order"]["name"] for _, _, info in risks}))
        lines.append(_t("morning_risks", lang, names=names))
    elif jobs:
        lines.append(T["morning_ok"][lang])
    return "\n".join(lines)


def machine_messages(changes: list[dict], context: agent.AgentContext, lang: str) -> list[str]:
    """Machine stops and repairs made on the dashboard (the chat already knows its own)."""
    messages = []
    for change in changes:
        if change.get("kind") != "machine" or change.get("source") == "chat":
            continue
        machine = change.get("machine_id")
        if not machine:
            continue
        if change.get("action") == "repair":
            messages.append(_t("machine_back", lang, machine=machine))
            continue
        if change.get("action") != "stop":
            continue
        end = change.get("end")
        until = _t("until", lang, when=texts.when(end, lang)) if end else T["until_repaired"][lang]
        reason = f" ({change['reason']})" if change.get("reason") else ""
        try:
            _, jobs = agent._controller_jobs(context)
        except Exception:
            jobs = []
        names = sorted({
            job.get("order_name") or job["order_id"] for job in jobs
            if job["machine_id"] == machine and job["end_at"] > str(change.get("start", ""))
            and (not end or job["start_at"] < end)
        })
        on_it = _t("on_it", lang, names="، ".join(names) if lang == "ar" else ", ".join(names)) if names else ""
        messages.append(_t("machine_stopped", lang, machine=machine, until=until, reason=reason, orders=on_it))
    return messages


def weather_messages(changes: list[dict], lang: str) -> list[str]:
    """Weather changes made on the dashboard, told at once whatever their effect.

    The comparison for the approved plan takes longer and is sent only for a
    big loss (see forecast_watch), so this message does not wait for it.
    """
    messages = []
    for change in changes:
        if change.get("kind") != "weather" or not change.get("start") or not change.get("end"):
            continue
        if change["end"] <= str(change.get("at", "")):
            continue  # It only covers hours that have passed.
        period = {"start": texts.when(change["start"], lang), "end": texts.when(change["end"], lang)}
        if change.get("action") == "remove":
            messages.append(_t("weather_over", lang, **period))
            continue
        percent = float(change.get("percent", 100))
        if percent == 100:
            continue
        text = _t("weather_down" if percent < 100 else "weather_up", lang, percent=f"{percent:g}", **period)
        if percent < 100 and database.latest_approved_plan() is not None:
            text += T["weather_plan"][lang]
        messages.append(text)
    return messages


def collect(context: agent.AgentContext, state: dict, lang: str,
            changes: list[dict] | None = None) -> list[str]:
    """Every notice due now, oldest kind first."""
    messages: list[str] = []
    messages.extend(machine_messages(changes or [], context, lang))
    messages.extend(order_messages(context, state, lang))
    morning = morning_summary(context, state, lang)
    if morning:
        messages.append(morning)
    return messages


def prime(context: agent.AgentContext, state: dict) -> None:
    """At startup: remember current risks and today's summary without sending them."""
    try:
        clock, jobs = agent._controller_jobs(context)
    except Exception:
        return
    stops = agent._downtime(context)
    told = state.setdefault("risks", set())
    for order_id, cause, info in _risks(context, clock, jobs, stops):
        told.add(f"{order_id}:{cause}:{info.get('finish', info.get('machine'))}")
    morning_summary(context, state, texts.default_language())
