"""React to solar forecast decreases for the latest approved plan.

A simulated weather event from the dashboard and a real Open-Meteo forecast
change are handled the same way:

1. Detect: the latest approved plan, its jobs that have not started, and a
   solar loss of at least THRESHOLD on those same jobs at their scheduled
   hours. Anything else stays silent.
2. Compare: three whole-plan rows computed in Python (old plan, stay on the
   current plan, best new plan). Committed work keeps its original values.
3. Draft: the best new plan is stored as a draft, not as a plan. No plan ID,
   no approval card, nothing queued.
4. Notice: the agent writes the wording from the report; if it fails, a
   deterministic fallback with the same rows is used.

When the manager asks to propose it, ``propose_draft`` reuses the draft (at
most REUSE_WINDOW_MINUTES old, same forecast revision) or recomputes it. The
pending plan is created only when the manager presses Approve
(``approval.approve_draft``).
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import agent
import database
import scheduler

# Trigger when the unstarted jobs lose at least this share of their solar.
THRESHOLD = 0.10
# A draft shown in a notice is reused this long if the forecast is unchanged.
REUSE_WINDOW_MINUTES = 30
# Weighted late count: a late priority 1 order counts 10, priority 2 counts 3.
PRIORITY_WEIGHTS = {1: 10, 2: 3, 3: 1}
ROW_FIELDS = ("cost_jod", "co2_kg", "solar_kwh", "grid_kwh", "on_time", "late")

FIRST_LINE = {
    "English": "The solar forecast changed for approved plan {plan_id}.",
    "Arabic": "تغيّرت توقعات الطاقة الشمسية للخطة المعتمدة {plan_id}.",
}
LAST_LINE = {
    "English": "Ask me to propose it if you want the plan card.",
    "Arabic": "اطلب مني اقتراحها إذا أردت بطاقة الخطة.",
}
ROW_LABELS = {
    "English": ("Old plan", "If we stay on the current plan", "New plan"),
    "Arabic": ("الخطة القديمة", "إذا بقينا على الخطة الحالية", "الخطة الجديدة"),
}
DELAYED_HEADING = {
    "English": "Delayed orders in the new plan:",
    "Arabic": "الطلبات المتأخرة في الخطة الجديدة:",
}
NO_DELAYED = {
    "English": "No orders are delayed.",
    "Arabic": "لا يوجد طلبات متأخرة.",
}
UNSCHEDULABLE_HEADING = {
    "English": "Orders that cannot be scheduled:",
    "Arabic": "طلبات لا يمكن جدولتها:",
}
STAYING_BETTER = {
    "English": "Staying on the current plan is better.",
    "Arabic": "البقاء على الخطة الحالية أفضل.",
}


class ForecastUnavailable(Exception):
    """The latest forecast could not be fetched; no numbers are invented."""


def log(message: str) -> None:
    print(f"[forecast] {message}")


# --- Small helpers -----------------------------------------------------------


def priority_weight(priority: Any, order_id: str = "?") -> int:
    """Weight of one late order. Legacy priorities above 3 count as 3."""
    try:
        value = int(priority)
    except (TypeError, ValueError):
        value = 2
    if value > 3:
        log(f"order {order_id} has legacy priority {value}; weighted as priority 3")
        value = 3
    return PRIORITY_WEIGHTS.get(max(1, value), 1)


def _order_priority(order_id: str) -> int:
    stored = database.get_order(order_id) or {}
    try:
        return int(stored.get("priority", 2))
    except (TypeError, ValueError):
        return 2


def rank_key(ranking: dict, option_id: str = "") -> tuple:
    """Lexicographic plan ranking; lower is better."""
    return (
        ranking["unschedulable"],
        ranking["weighted_late"],
        ranking["late_hours"],
        ranking["grid_kwh"],
        ranking["cost_jod"],
        ranking["co2_kg"],
        option_id,
    )


def _parse(value: str) -> datetime:
    return datetime.fromisoformat(str(value)[:16])


def _round_totals(totals: dict) -> dict:
    return {
        "solar_kwh": round(totals["solar_kwh"] + 0.0, 2),
        "grid_kwh": round(totals["grid_kwh"] + 0.0, 2),
        "cost_jod": round(totals["cost_jod"] + 0.0, 3),
        "co2_kg": round(totals["co2_kg"] + 0.0, 2),
    }


def _zero() -> dict:
    return {"solar_kwh": 0.0, "grid_kwh": 0.0, "cost_jod": 0.0, "co2_kg": 0.0}


def _add(*parts: dict) -> dict:
    total = _zero()
    for part in parts:
        for key in total:
            total[key] += float(part.get(key, 0.0))
    return total


def _job_key(job: dict) -> tuple:
    return (job["machine_id"], job["order_id"], str(job["start_at"])[:16])


def _job_metrics(jobs: list[dict], factory: dict, forecast: dict, tariff: dict) -> list[dict]:
    """Solar, grid, cost, and CO2 of each job, all jobs evaluated together."""
    labelled = [dict(job, order_id=f"#{index}") for index, job in enumerate(jobs)]
    metrics = scheduler._energy_metrics(labelled, factory, forecast, tariff, set())
    return [dict(metrics[f"#{index}"]) for index in range(len(jobs))]


def _events_key(events: list[dict]) -> str:
    return ",".join(sorted(f"{e['id']}={float(e['percent']):g}" for e in events))


def _event_tuples(events: list[dict]) -> set[tuple]:
    found = set()
    for event in events or []:
        try:
            found.add((str(event["id"]), str(event["start"])[:16], str(event["end"])[:16],
                       round(float(event["percent"]), 1)))
        except (KeyError, TypeError, ValueError):
            continue
    return found


# --- Forecast ----------------------------------------------------------------


def _solar_settings(factory: dict) -> tuple[float, float]:
    config = factory.get("solar", {})
    return float(config.get("peak_kw", 80.0)), float(config.get("loss_factor", 0.8))


def forecast_dates(plan: dict) -> list[str]:
    """The fixed dates a plan's forecast revision is measured on.

    From the plan's first job day to its last job day or latest deadline.
    They depend on the approved plan only, so the clock moving on does not
    by itself count as a new forecast revision.
    """
    days = [job["start_at"][:10] for job in plan.get("jobs", [])]
    days += [str(row["deadline"])[:10] for row in plan.get("orders", [])]
    if not days:
        return []
    first = datetime.fromisoformat(min(days)).date()
    last = datetime.fromisoformat(max(days)).date()
    result = []
    while first <= last:
        result.append(first.isoformat())
        first += timedelta(days=1)
    return result


def raw_forecast(dates: list[str], factory: dict, context, force_refresh: bool = False) -> dict:
    """The raw Open-Meteo curves for these dates; raises if any is missing."""
    peak_kw, loss_factor = _solar_settings(factory)
    curves = {}
    for day in dates:
        curve = context.solar_curve(day, peak_kw=peak_kw, loss_factor=loss_factor,
                                    force_refresh=force_refresh)
        if getattr(curve, "source", "") == "fallback":
            curve = context.solar_curve(day, peak_kw=peak_kw, loss_factor=loss_factor,
                                        force_refresh=True)
        if getattr(curve, "source", "") == "fallback":
            raise ForecastUnavailable(f"no forecast for {day}")
        curves[day] = [dict(item) for item in curve]
    return curves


def with_events(raw: dict, events: list[dict], factory: dict) -> dict:
    peak_kw, loss_factor = _solar_settings(factory)
    return {day: agent._apply_events(curve, events, peak_kw * loss_factor) for day, curve in raw.items()}


def revision_of(raw: dict, events: list[dict], dates: list[str]) -> str:
    """A short fingerprint of the forecast: raw curves plus weather events."""
    touching = agent._events_between(events, dates[0], dates[-1]) if dates else []
    payload = {
        "raw": {day: [round(float(item["solar_kw"]), 1) for item in raw[day]] for day in sorted(raw)},
        "events": sorted(_event_tuples(touching)),
    }
    digest = hashlib.sha1(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()
    return digest[:12]


def current_revision(dates: list[str], context=None) -> str:
    """The forecast revision now, on the given dates."""
    context = context or agent.AgentContext()
    factory = context.get_json(f"{context.factory_url}/config")
    raw = raw_forecast(dates, factory, context)
    return revision_of(raw, agent._weather_events(context), dates)


# --- Detection ---------------------------------------------------------------


def _usable_hour_hit(changed: list[dict], orders: list[dict], now: datetime, factory: dict) -> bool:
    """True if a changed event covers a working hour an unstarted order can use."""
    if not changed or not orders:
        return False
    work_start, work_end = scheduler._work_window(factory)
    first = now.replace(minute=0, second=0, microsecond=0)
    if first < now:
        first += timedelta(hours=1)
    deadlines = [_parse(order["deadline"]) for order in orders]
    last = max(deadlines)
    for event in changed:
        hour = max(_parse(event["start"]), first)
        end = min(_parse(event["end"]), last)
        while hour < end:
            if work_start <= hour.hour < work_end and any(
                hour + timedelta(hours=1) <= deadline for deadline in deadlines
            ):
                return True
            hour += timedelta(hours=1)
    return False


def detect(context, trigger: str = "event", force_refresh: bool = False) -> dict | None:
    """Return the detection state for a qualifying decrease, or None.

    ``trigger`` is "event" (a weather-event revision from the controller)
    or "monitor" (the periodic real-forecast check). Raises
    ForecastUnavailable when the latest forecast cannot be fetched.
    """
    record = database.latest_approved_plan()
    if record is None:
        return None
    plan = record["plan"]
    orders, busy, unstarted = agent._replan_inputs(record, context)
    if not unstarted or not orders:
        return None
    factory = context.get_json(f"{context.factory_url}/config")
    tariff = agent._tariff_for(factory, context)
    now = datetime.fromisoformat(agent.tool_get_clock({}, context)["clock"])
    events = agent._weather_events(context)
    plan_events = plan.get("weather_events", [])

    if trigger == "event":
        changed_keys = _event_tuples(events) ^ _event_tuples(plan_events)
        changed = [
            {"id": key[0], "start": key[1], "end": key[2], "percent": key[3]} for key in changed_keys
        ]
        if not _usable_hour_hit(changed, orders, now, factory):
            return None

    dates = forecast_dates(plan)
    raw = raw_forecast(dates, factory, context, force_refresh=force_refresh)
    new_fc = with_events(raw, events, factory)
    approved_fc = with_events(raw, plan_events, factory)
    stored = plan.get("forecast_at_plan") or {}
    original_fc = dict(approved_fc)
    original_fc.update(stored)
    # Both paths compare against the forecast stored when the plan was
    # approved. Dates missing from the stored forecast fall back to the
    # current raw forecast plus the plan's weather events.
    old_fc = original_fc

    jobs = plan.get("jobs", [])
    unstarted_keys = {_job_key(job) for job in unstarted}
    unstarted_idx = [i for i, job in enumerate(jobs) if _job_key(job) in unstarted_keys]
    if not unstarted_idx:
        return None
    old_metrics = _job_metrics(jobs, factory, old_fc, tariff)
    new_metrics = _job_metrics(jobs, factory, new_fc, tariff)
    old_solar = round(sum(old_metrics[i]["solar_kwh"] for i in unstarted_idx), 2)
    new_solar = round(sum(new_metrics[i]["solar_kwh"] for i in unstarted_idx), 2)
    if old_solar <= 0:
        return None
    if new_solar > old_solar * (1.0 - THRESHOLD) + 1e-9:
        return None

    touching = agent._events_between(events, dates[0], dates[-1]) if dates else []
    revision = revision_of(raw, events, dates)
    events_key = _events_key(touching)
    return {
        "record": record,
        "orders": orders,
        "busy": busy,
        "unstarted": unstarted,
        "unstarted_idx": unstarted_idx,
        "now": now,
        "factory": factory,
        "tariff": tariff,
        "dates": dates,
        "new_fc": new_fc,
        "original_fc": original_fc,
        "old_solar": old_solar,
        "new_solar": new_solar,
        "revision": revision,
        "events_key": events_key,
        "key": f"{record['plan_id']}|{revision}|{events_key}",
    }


# --- Comparison --------------------------------------------------------------


def _row(totals: dict, on_time: int, late: int) -> dict:
    row = _round_totals(totals)
    row["on_time"] = on_time
    row["late"] = late
    return {field: row[field] for field in ROW_FIELDS}


def _whole_plan_orders(plan: dict, remaining_ids: set[str], candidate: dict | None,
                       committed_finish: dict[str, datetime]) -> dict:
    """Order outcomes for the whole approved plan with a candidate replacement.

    ``candidate`` None means "stay": every order keeps its planned finish.
    """
    cand_rows = {row["id"]: row for row in (candidate or {}).get("orders", [])}
    cand_infeasible = {item["order_id"]: item for item in (candidate or {}).get("infeasible", [])}
    on_time = late = late_hours = weighted = 0
    delayed: list[dict] = []
    unschedulable: list[dict] = []
    for row in plan.get("orders", []):
        order_id = row["id"]
        deadline = _parse(row["deadline"])
        priority = _order_priority(order_id)
        if candidate is not None and order_id in remaining_ids:
            if order_id in cand_infeasible or order_id not in cand_rows:
                reason = cand_infeasible.get(order_id, {}).get("reason", "could not be scheduled")
                unschedulable.append({
                    "order_id": order_id, "priority": priority,
                    "deadline": row["deadline"], "reason": reason,
                })
                continue
            finish = _parse(cand_rows[order_id]["finish_at"])
            if order_id in committed_finish:
                finish = max(finish, committed_finish[order_id])
        else:
            finish = _parse(row["finish_at"])
        if finish <= deadline:
            on_time += 1
            continue
        hours = int((finish - deadline).total_seconds() // 3600)
        late += 1
        late_hours += hours
        weighted += priority_weight(priority, order_id)
        delayed.append({
            "order_id": order_id, "priority": priority, "deadline": row["deadline"],
            "finish_at": finish.strftime("%Y-%m-%dT%H:%M"), "late_hours": hours,
        })
    return {
        "on_time": on_time, "late": late, "late_hours": late_hours,
        "weighted_late": weighted, "delayed": delayed, "unschedulable": unschedulable,
    }


def _candidates(det: dict, context) -> list[tuple[str, dict]]:
    """The standard replan, plus the alternatives when it delays or drops orders."""
    inputs = agent._planning_inputs(context, orders=det["orders"], busy=det["busy"])
    standard = agent._build(inputs, context, "solarflow", allow_late=True)
    standard["option"] = "standard"
    standard["option_description"] = "Standard SolarFlow replan: each order on one machine, solar first."
    built = [("standard", standard)]
    if standard["totals"].get("late") or standard["infeasible"]:
        for option in agent.ALTERNATIVE_OPTIONS:
            try:
                built.append((option, agent._build_option(inputs, context, option)))
            except ValueError as error:  # e.g. no extended hours configured
                log(f"option {option} skipped: {error}")
    return built


def build_report(det: dict, context) -> tuple[dict, dict]:
    """The three-row comparison and the best new plan (as a draft plan)."""
    record = det["record"]
    plan = record["plan"]
    plan_id = record["plan_id"]
    jobs = plan.get("jobs", [])
    factory, tariff = det["factory"], det["tariff"]
    unstarted_idx = set(det["unstarted_idx"])
    committed_idx = [i for i in range(len(jobs)) if i not in unstarted_idx]

    original = _job_metrics(jobs, factory, det["original_fc"], tariff)
    latest = _job_metrics(jobs, factory, det["new_fc"], tariff)
    committed = _add(*(original[i] for i in committed_idx))
    stay_unstarted = _add(*(latest[i] for i in unstarted_idx))
    committed_finish: dict[str, datetime] = {}
    for i in committed_idx:
        end = _parse(jobs[i]["end_at"])
        order_id = jobs[i]["order_id"]
        committed_finish[order_id] = max(end, committed_finish.get(order_id, end))

    totals = plan.get("totals", {})
    old_row = {field: totals.get(field, 0) for field in ROW_FIELDS}
    remaining_ids = {order["id"] for order in det["orders"]}
    stay_orders = _whole_plan_orders(plan, remaining_ids, None, committed_finish)
    stay_totals = _round_totals(_add(committed, stay_unstarted))
    stay_row = _row(stay_totals, stay_orders["on_time"], stay_orders["late"])
    stay_rank = dict(stay_totals, unschedulable=0, weighted_late=stay_orders["weighted_late"],
                     late_hours=stay_orders["late_hours"])

    scored = []
    for option, candidate in _candidates(det, context):
        outcome = _whole_plan_orders(plan, remaining_ids, candidate, committed_finish)
        whole = _round_totals(_add(committed, candidate["totals"]))
        ranking = dict(whole, unschedulable=len(outcome["unschedulable"]),
                       weighted_late=outcome["weighted_late"], late_hours=outcome["late_hours"])
        scored.append((rank_key(ranking, option), option, candidate, outcome, whole, ranking))
    scored.sort(key=lambda item: item[0])
    _, option, best, outcome, whole, ranking = scored[0]
    new_row = _row(whole, outcome["on_time"], outcome["late"])
    staying_better = rank_key(ranking)[:6] > rank_key(stay_rank)[:6]

    agent._count_started_work(best, det["busy"])
    draft = dict(best)
    draft["replaces_plan_id"] = plan_id
    draft["forecast_change"] = {"base_plan_id": plan_id, "option": option}
    draft["option"] = "replan"
    draft["option_description"] = (
        f"Replaces the jobs of {plan_id} that have not started, using the latest solar forecast"
        + ("" if option == "standard" else f" ({best.get('option_description', option)})")
        + "."
    )
    report = {
        "plan_id": plan_id,
        "clock": det["now"].strftime("%Y-%m-%dT%H:%M"),
        "forecast_revision": det["revision"],
        "forecast_dates": det["dates"],
        "unstarted_jobs": len(unstarted_idx),
        "rows": {"old_plan": old_row, "stay": stay_row, "new_plan": new_row},
        "delayed": outcome["delayed"],
        "unschedulable": outcome["unschedulable"],
        "staying_is_better": staying_better,
        "new_plan_option": option,
        "options_tried": [item[1] for item in scored],
        "ranking": {"stay": stay_rank, "new_plan": ranking},
    }
    return report, draft


# --- Notices ------------------------------------------------------------------


def _same_change(det: dict) -> bool:
    """True if this change was already reported (or skipped at startup)."""
    if database.notice_seen(det["key"]):
        return True
    last = database.last_notice(det["record"]["plan_id"])
    # Same weather events and no further 10% drop since the last notice:
    # only the raw forecast drifted, which is not a new qualifying change.
    return bool(
        last
        and last["events_key"] == det["events_key"]
        and det["new_solar"] > float(last["new_solar_kwh"]) * (1.0 - THRESHOLD) + 1e-9
    )


def check_for_notice(context=None, trigger: str = "event", force_refresh: bool = False,
                     alerted: set[str] | None = None) -> dict | None:
    """Detect, compare, store the draft, and return one notice alert, or None."""
    context = context or agent.AgentContext()
    try:
        det = detect(context, trigger, force_refresh)
    except ForecastUnavailable as error:
        log(f"latest forecast unavailable ({error}); no notice sent")
        return None
    if det is None or _same_change(det):
        return None
    report, draft_plan = build_report(det, context)
    draft_id = database.create_draft(det["record"]["plan_id"], draft_plan, report, det["revision"])
    database.record_notice(det["key"], det["record"]["plan_id"], det["events_key"], det["new_solar"])
    if alerted is not None:
        alerted.add(det["key"])
    database.log_event("forecast_notice", {"plan_id": report["plan_id"], "draft_id": draft_id,
                                           "trigger": trigger})
    return {
        "kind": "forecast_notice",
        "plan_id": report["plan_id"],
        "draft_id": draft_id,
        "report": report,
        "proposed_plan_id": None,
        "message": fallback_notice(report),
    }


def prime(context=None) -> bool:
    """At startup: mark the current state as seen without sending anything."""
    context = context or agent.AgentContext()
    try:
        det = detect(context, "monitor")
    except Exception as error:  # Offline controller or forecast: nothing to skip.
        log(f"startup check skipped ({type(error).__name__})")
        return False
    if det is None:
        return False
    return database.record_notice(det["key"], det["record"]["plan_id"], det["events_key"],
                                  det["new_solar"], sent=False)


def _row_line(label: str, row: dict, arabic: bool) -> str:
    if arabic:
        return (
            f"{label}: التكلفة {row['cost_jod']} دينار | CO2 {row['co2_kg']} كغ | "
            f"شمسي {row['solar_kwh']} kWh | شبكة {row['grid_kwh']} kWh | "
            f"في الموعد {row['on_time']}، متأخر {row['late']}"
        )
    return (
        f"{label}: cost {row['cost_jod']} JOD | CO2 {row['co2_kg']} kg | "
        f"solar {row['solar_kwh']} kWh | grid {row['grid_kwh']} kWh | "
        f"on time {row['on_time']}, late {row['late']}"
    )


def delayed_line(item: dict) -> str:
    return (
        f"{item['order_id']} · P{item['priority']} · deadline {item['deadline']} · "
        f"finishes {item['finish_at']} · {item['late_hours']}h late"
    )


def fallback_notice(report: dict, language: str = "English") -> str:
    """The deterministic notice: the same rows, no proposal, no buttons."""
    arabic = language == "Arabic"
    rows = report["rows"]
    language = "Arabic" if arabic else "English"
    lines = [FIRST_LINE[language].format(plan_id=report["plan_id"]), ""]
    labels = ROW_LABELS[language]
    lines.append(_row_line(labels[0], rows["old_plan"], arabic))
    lines.append(_row_line(labels[1], rows["stay"], arabic))
    lines.append(_row_line(labels[2], rows["new_plan"], arabic))
    lines.append("")
    if report["delayed"]:
        lines.append(DELAYED_HEADING[language])
        lines.extend(f"- {delayed_line(item)}" for item in report["delayed"])
    else:
        lines.append(NO_DELAYED[language])
    if report["unschedulable"]:
        lines.append(UNSCHEDULABLE_HEADING[language])
        lines.extend(
            f"- {item['order_id']} · P{item['priority']} · deadline {item['deadline']}: {item['reason']}"
            for item in report["unschedulable"]
        )
    if report["staying_is_better"]:
        lines.append(STAYING_BETTER[language])
    lines.append("")
    lines.append(LAST_LINE["Arabic" if arabic else "English"])
    return "\n".join(lines)


ARABIC = re.compile(r"[؀-ۿ]")


def manager_language(user_id: int) -> str:
    """Arabic if the manager's latest message is Arabic, else English."""
    try:
        history = database.get_chat_history(user_id, 20, idle_hours=24 * 30)
    except Exception:
        return "English"
    for item in reversed(history):
        if item["role"] == "user":
            return "Arabic" if ARABIC.search(item["text"]) else "English"
    return "English"


DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2})?")
NUMBER_RE = re.compile(r"(?<![\w.:-])\d+(?:\.\d+)?")
LIST_MARKER_RE = re.compile(r"(?m)^\s*\d+[.)]\s+")


def _allowed_numbers(value: Any, found: set[str]) -> set[str]:
    if isinstance(value, bool):
        return found
    if isinstance(value, (int, float)):
        number = float(value)
        for text in (str(value), f"{number:g}", f"{number:.1f}", f"{number:.2f}", f"{number:.3f}"):
            found.add(text)
    elif isinstance(value, str):
        # Dates, order IDs, and reasons are copied from the report too.
        for token in re.findall(r"\d+(?:\.\d+)?", value):
            found.add(token)
    elif isinstance(value, dict):
        for item in value.values():
            _allowed_numbers(item, found)
    elif isinstance(value, list):
        for item in value:
            _allowed_numbers(item, found)
    return found


def _numbers_in(text: str, report: dict) -> list[float]:
    """Numbers the agent wrote, ignoring plan IDs, order IDs, and dates."""
    cleaned = LIST_MARKER_RE.sub("", text)
    cleaned = DATE_RE.sub(" ", cleaned)
    identifiers = {report["plan_id"]}
    identifiers.update(item["order_id"] for item in report.get("delayed", []))
    identifiers.update(item["order_id"] for item in report.get("unschedulable", []))
    for identifier in identifiers:
        cleaned = cleaned.replace(identifier, " ")
    return [float(token) for token in NUMBER_RE.findall(cleaned)]


def _row_matches(line: str, row: dict, report: dict) -> bool:
    """True if the line has every row figure exactly once."""
    remaining = _numbers_in(line, report)
    for field in ROW_FIELDS:
        target = float(row[field])
        for index, number in enumerate(remaining):
            if abs(number - target) <= 1e-9:
                del remaining[index]
                break
        else:
            return False
    return True


def _find_row_line(text: str, label: str) -> str | None:
    """The single line that starts with a row label, if there is one."""
    lines = []
    for line in text.splitlines():
        start = line.strip().lstrip("-•*# ").strip()
        if start.startswith(label):
            lines.append(line)
    return lines[0] if len(lines) == 1 else None


def _has_line(text: str, expected: str) -> bool:
    return " ".join(expected.split()) in " ".join(text.split())


def valid_agent_notice(text: str, report: dict, language: str = "English") -> bool:
    """Reject agent wording that omits required rows or invents numbers."""
    language = "Arabic" if language == "Arabic" else "English"
    if not text or report["plan_id"] not in text:
        return False
    if "EV-" in text or "%" in text or "٪" in text:
        return False
    if re.search(r"PLAN-[0-9a-f]{8}", text.replace(report["plan_id"], "")):
        return False  # A new plan has no plan ID yet.

    labels = ROW_LABELS[language]
    for label, key in zip(labels, ("old_plan", "stay", "new_plan")):
        line = _find_row_line(text, label)
        if line is None or not _row_matches(line, report["rows"][key], report):
            return False

    if report["delayed"]:
        if DELAYED_HEADING[language] not in text:
            return False
        for item in report["delayed"]:
            if not _has_line(text, delayed_line(item)):
                return False
    elif not _has_line(text, NO_DELAYED[language]):
        return False

    if report["unschedulable"]:
        if UNSCHEDULABLE_HEADING[language] not in text:
            return False
        for item in report["unschedulable"]:
            if item["order_id"] not in text or item["reason"] not in text:
                return False

    if report["staying_is_better"] and not _has_line(text, STAYING_BETTER[language]):
        return False

    allowed = {float(token) for token in _allowed_numbers(report, set())}
    for number in _numbers_in(text, report):
        if not any(abs(number - value) <= 1e-9 for value in allowed):
            return False
    return True


def _finish_lines(text: str, report: dict, language: str) -> str:
    """Make the first and last lines exactly the required ones."""
    lines = [line for line in text.strip().splitlines()]
    first = FIRST_LINE.get(language, FIRST_LINE["English"]).format(plan_id=report["plan_id"])
    last = LAST_LINE.get(language, LAST_LINE["English"])
    if not lines or lines[0].strip() != first:
        if lines and report["plan_id"] in lines[0]:
            lines[0] = first
        else:
            lines.insert(0, first)
    if lines[-1].strip() != last:
        lines.append(last)
    return "\n".join(lines)


def write_notice(user_id: int, report: dict, client=None, model: str | None = None) -> str:
    """The notice text: the agent's wording, or the deterministic fallback.

    The agent copies numbers from the report and may read tools, but it is
    given no proposal tool. The text is added to the conversation history so
    follow-ups such as "propose it" work.
    """
    language = manager_language(user_id)
    text = None
    try:
        written = agent.compose_forecast_notice(report, language, client=client, model=model)
        if valid_agent_notice(written, report, language):
            text = _finish_lines(written, report, language)
        else:
            log("agent notice rejected (numbers or details not from the report); using the fallback")
    except Exception as error:
        log(f"agent notice failed ({type(error).__name__}: {error}); using the fallback")
    if text is None:
        text = fallback_notice(report, language)
    agent.remember_alert(user_id, text)
    return text


# --- Proposal on request -------------------------------------------------------


def _age_minutes(draft: dict, now: datetime) -> float:
    created = datetime.strptime(draft["created_at"], "%Y-%m-%dT%H:%M:%S")
    return (now - created).total_seconds() / 60.0


def _summary(draft_id: str, report: dict, reused: bool, changes: list[str]) -> dict:
    result = {
        "draft_id": draft_id,
        "reused": reused,
        "base_plan_id": report["plan_id"],
        "rows": report["rows"],
        "delayed": report["delayed"],
        "unschedulable": report["unschedulable"],
        "staying_is_better": report["staying_is_better"],
        "note": (
            "This is a draft shown as a card with Approve and Reject. No plan is "
            "pending and nothing is queued until the manager presses Approve."
        ),
    }
    if changes:
        result["what_changed"] = changes
    return result


def propose_draft(context=None, now: datetime | None = None) -> dict:
    """Show the forecast-change replacement as a card (a draft, not a plan).

    Reuse the stored draft if it is at most REUSE_WINDOW_MINUTES old and the
    forecast revision is unchanged; otherwise recompute from the latest
    forecast and clock and say what changed.
    """
    context = context or agent.AgentContext()
    now = now or datetime.now()
    record = database.latest_approved_plan()
    if record is None:
        raise ValueError("there is no approved plan, so there is nothing to replace")
    draft = database.latest_draft(record["plan_id"])
    changes: list[str] = []
    if draft is not None:
        report = draft["report"]
        try:
            revision = current_revision(report["forecast_dates"], context)
        except ForecastUnavailable:
            raise ValueError("the latest forecast could not be fetched; try again later")
        fresh = _age_minutes(draft, now) <= REUSE_WINDOW_MINUTES
        if fresh and revision == draft["forecast_revision"]:
            return _summary(draft["draft_id"], report, True, [])
        if not fresh:
            changes.append(f"more than {REUSE_WINDOW_MINUTES} minutes passed since the notice")
        if revision != draft["forecast_revision"]:
            changes.append("the solar forecast changed since the notice")

    det = _detection_for_proposal(record, context)
    if not det["unstarted_idx"] or not det["orders"]:
        raise ValueError(
            f"every job of {record['plan_id']} has already started or finished, so there is nothing to replan"
        )
    report, draft_plan = build_report(det, context)
    if draft is not None:
        old = draft["report"]
        if old.get("clock") != report["clock"]:
            changes.append(f"the clock moved from {old.get('clock')} to {report['clock']}")
        if old["rows"]["new_plan"] != report["rows"]["new_plan"]:
            changes.append("the new plan's figures changed (see rows)")
    else:
        changes.append("no earlier notice was found, so the comparison was computed now")
    draft_id = database.create_draft(record["plan_id"], draft_plan, report, det["revision"])
    return _summary(draft_id, report, False, changes)


def _detection_for_proposal(record: dict, context) -> dict:
    """The detection state without the trigger rules (the manager asked)."""
    plan = record["plan"]
    orders, busy, unstarted = agent._replan_inputs(record, context)
    factory = context.get_json(f"{context.factory_url}/config")
    tariff = agent._tariff_for(factory, context)
    now = datetime.fromisoformat(agent.tool_get_clock({}, context)["clock"])
    events = agent._weather_events(context)
    dates = forecast_dates(plan)
    try:
        raw = raw_forecast(dates, factory, context)
    except ForecastUnavailable:
        raise ValueError("the latest forecast could not be fetched; try again later")
    new_fc = with_events(raw, events, factory)
    original_fc = with_events(raw, plan.get("weather_events", []), factory)
    original_fc.update(plan.get("forecast_at_plan") or {})
    keys = {_job_key(job) for job in unstarted}
    jobs = plan.get("jobs", [])
    return {
        "record": record, "orders": orders, "busy": busy, "unstarted": unstarted,
        "unstarted_idx": [i for i, job in enumerate(jobs) if _job_key(job) in keys],
        "now": now, "factory": factory, "tariff": tariff, "dates": dates,
        "new_fc": new_fc, "original_fc": original_fc,
        "revision": revision_of(raw, events, dates),
    }
