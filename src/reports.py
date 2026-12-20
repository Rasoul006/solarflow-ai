"""PDF reports for SolarFlow AI, in Arabic or English.

The agent writes every report as a CSV (for spreadsheets) and as a PDF (for
reading and sharing). Every number in a PDF is copied from a plan or a
summary that Python already computed; this module only lays it out.

Uses fpdf2 with the bundled Tajawal font (Arabic and Latin, SIL Open Font
License, data/fonts). Arabic letters are joined and laid out right to left
by fpdf2's text shaping, which needs the ``uharfbuzz`` package; without it
the report is still written, with unjoined Arabic letters. Times are shown
in the 12-hour clock (AM/PM).
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from fpdf import FPDF

import texts

FONT_DIR = Path(__file__).resolve().parent.parent / "data" / "fonts"
FONT = "Tajawal"

# Brand colours: solar amber, deep blue text, soft panels.
AMBER = (245, 158, 11)
NAVY = (15, 23, 42)
MUTED = (100, 116, 139)
PANEL = (241, 245, 249)
GREEN = (22, 163, 74)
RED = (220, 38, 38)

WORDS = {
    "plan_title": {"ar": "خطة الإنتاج", "en": "Production plan"},
    "monthly_title": {"ar": "التقرير الشهري", "en": "Monthly report"},
    "generated": {"ar": "أُنشئ", "en": "Generated"},
    "page": {"ar": "صفحة", "en": "Page"},
    "solar": {"ar": "طاقة شمسية", "en": "Solar"},
    "grid": {"ar": "كهرباء الشبكة", "en": "Grid"},
    "cost": {"ar": "كلفة الكهرباء", "en": "Electricity cost"},
    "co2": {"ar": "الانبعاثات", "en": "Emissions"},
    "on_time": {"ar": "بالموعد", "en": "On time"},
    "late": {"ar": "متأخر", "en": "Late"},
    "vs_traditional": {
        "ar": "مقارنة بالجدولة التقليدية (أبكر بدء، بدون مراعاة الشمس والتعرفة):",
        "en": "Against the traditional schedule (earliest start, ignoring solar and tariff):",
    },
    "saved_cost": {"ar": "توفير الكلفة", "en": "Cost saved"},
    "saved_percent": {"ar": "نسبة التوفير", "en": "Saved"},
    "saved_co2": {"ar": "انبعاثات أقل", "en": "CO2 avoided"},
    "saved_grid": {"ar": "شبكة أقل", "en": "Grid avoided"},
    "saved_line": {
        "ar": "مقارنة بالجدولة التقليدية (أبكر بدء): وفّرت {cost} دينار ({pct}%) و{co2} كغ CO2 و{grid} kWh من الشبكة.",
        "en": "Against the traditional schedule (earliest start): saves {cost} JOD ({pct}%), {co2} kg CO2 and {grid} kWh of grid power.",
    },
    "orders": {"ar": "الطلبات", "en": "Orders"},
    "jobs": {"ar": "جدول الآلات", "en": "Machine schedule"},
    "order": {"ar": "الطلب", "en": "Order"},
    "units": {"ar": "الكمية", "en": "Units"},
    "machine": {"ar": "الآلة", "en": "Machine"},
    "start": {"ar": "البداية", "en": "Start"},
    "finish": {"ar": "النهاية", "en": "Finish"},
    "deadline": {"ar": "موعد التسليم", "en": "Deadline"},
    "status": {"ar": "الحالة", "en": "Status"},
    "class": {"ar": "التصنيف", "en": "Class"},
    "time": {"ar": "الوقت", "en": "Time"},
    "cost_short": {"ar": "الكلفة", "en": "Cost"},
    "cannot": {"ar": "طلبات ما بتلحق موعدها (مش بهالخطة)", "en": "Cannot meet the deadline (not in this plan)"},
    "classes": {
        "ar": "أ = بالموعد على الشمس فقط · ب = بالموعد مع كهرباء الشبكة · ج = متأخر",
        "en": "A = on time on solar alone · B = on time with grid power · C = late",
    },
    "option": {"ar": "الخيار", "en": "Option"},
    "shift": {"ar": "الوردية", "en": "Shift"},
    "plans": {"ar": "الخطط المعتمدة", "en": "Approved plans"},
    "plan": {"ar": "الخطة", "en": "Plan"},
    "deliveries": {"ar": "التسليمات", "en": "Deliveries"},
    "compliance": {"ar": "الالتزام بالمواعيد", "en": "On-time delivery"},
    "saved": {"ar": "التوفير", "en": "Saved"},
    "saved_month": {
        "ar": "التوفير مقارنة بالجدولة التقليدية: {cost} دينار، {co2} كغ CO2، {grid} kWh من الشبكة.",
        "en": "Saved against the traditional schedule: {cost} JOD, {co2} kg CO2, {grid} kWh of grid power.",
    },
    "no_plans": {"ar": "ما في خطط معتمدة بهالشهر.", "en": "No approved plans started in this month."},
    "col_solar": {"ar": "شمس kWh", "en": "Solar kWh"},
    "col_grid": {"ar": "شبكة kWh", "en": "Grid kWh"},
    "col_cost": {"ar": "الكلفة", "en": "Cost JOD"},
    "col_co2": {"ar": "CO2 كغ", "en": "CO2 kg"},
    "col_saved": {"ar": "التوفير", "en": "Saved JOD"},
    "total": {"ar": "المجموع", "en": "Total"},
    "jod": {"ar": "دينار", "en": "JOD"},
    "kg": {"ar": "كغ", "en": "kg"},
    "late_by": {"ar": "متأخر {h} س", "en": "late {h} h"},
}
CLASS_AR = {"A": "أ", "B": "ب", "C": "ج"}


def _w(key: str, lang: str, **values) -> str:
    text = WORDS[key][lang]
    return text.format(**values) if values else text


def _clean(value) -> str:
    text = "" if value is None else str(value)
    return text.replace("CO₂", "CO2").replace("₂", "2")


class _Report(FPDF):
    def __init__(self, title: str, subtitle: str, lang: str) -> None:
        super().__init__(orientation="P", unit="mm", format="A4")
        self.lang = lang
        self.rtl = lang == "ar"
        self.report_title = title
        self.subtitle = subtitle
        self.add_font(FONT, "", str(FONT_DIR / "Tajawal-Regular.ttf"))
        self.add_font(FONT, "B", str(FONT_DIR / "Tajawal-Bold.ttf"))
        try:
            self.set_text_shaping(True)
        except Exception:  # uharfbuzz missing: Arabic letters stay unjoined.
            pass
        self.set_auto_page_break(auto=True, margin=16)
        self.add_page()

    @property
    def align(self) -> str:
        return "R" if self.rtl else "L"

    def header(self) -> None:
        self.set_fill_color(*NAVY)
        self.rect(0, 0, self.w, 24, "F")
        self.set_fill_color(*AMBER)
        self.rect(0, 24, self.w, 1.2, "F")
        self.set_text_color(255, 255, 255)
        self.set_xy(self.l_margin, 5)
        self.set_font(FONT, "B", 15)
        self.cell(0, 8, _clean(f"SolarFlow AI · {self.report_title}"), align=self.align,
                  new_x="LMARGIN", new_y="NEXT")
        self.set_font(FONT, "", 9)
        self.cell(0, 6, _clean(self.subtitle), align=self.align, new_x="LMARGIN", new_y="NEXT")
        self.set_text_color(*NAVY)
        self.set_y(30)

    def footer(self) -> None:
        self.set_y(-12)
        self.set_font(FONT, "", 8)
        self.set_text_color(*MUTED)
        self.cell(0, 5, f"{_w('page', self.lang)} {self.page_no()}", align="C")
        self.set_text_color(*NAVY)

    def heading(self, text: str) -> None:
        self.ln(3)
        self.set_font(FONT, "B", 12)
        self.cell(0, 8, _clean(text), align=self.align, new_x="LMARGIN", new_y="NEXT")
        self.set_draw_color(*AMBER)
        y = self.get_y()
        self.line(self.l_margin, y, self.w - self.r_margin, y)
        self.ln(2)

    def paragraph(self, text: str, size: int = 10, color=NAVY) -> None:
        self.set_font(FONT, "", size)
        self.set_text_color(*color)
        self.multi_cell(0, 5.5, _clean(text), align=self.align, new_x="LMARGIN", new_y="NEXT")
        self.set_text_color(*NAVY)

    def tiles(self, items: list[tuple[str, str]], accent=AMBER) -> None:
        """A row of key-figure tiles: (label, value)."""
        if self.rtl:
            items = list(reversed(items))
        gap = 3
        usable = self.w - self.l_margin - self.r_margin
        width = (usable - gap * (len(items) - 1)) / len(items)
        top = self.get_y()
        for index, (label, value) in enumerate(items):
            x = self.l_margin + index * (width + gap)
            self.set_fill_color(*PANEL)
            self.rect(x, top, width, 18, "F")
            self.set_fill_color(*accent)
            self.rect(x, top, width, 1, "F")
            self.set_xy(x, top + 2.5)
            self.set_font(FONT, "", 8)
            self.set_text_color(*MUTED)
            self.cell(width, 5, _clean(label), align="C")
            self.set_xy(x, top + 8)
            self.set_font(FONT, "B", 12)
            self.set_text_color(*NAVY)
            self.cell(width, 7, _clean(value), align="C")
        self.set_y(top + 21)

    def table(self, header: list[str], rows: list[list], widths: list[float],
              colors: list[tuple | None] | None = None) -> None:
        """A table; in Arabic the columns run right to left."""
        if self.rtl:
            header = list(reversed(header))
            rows = [list(reversed(row)) for row in rows]
            widths = list(reversed(widths))
        usable = self.w - self.l_margin - self.r_margin
        scale = usable / sum(widths)
        widths = [w * scale for w in widths]
        self.set_font(FONT, "B", 8.5)
        self.set_fill_color(*NAVY)
        self.set_text_color(255, 255, 255)
        for title, width in zip(header, widths):
            self.cell(width, 7, _clean(title), border=0, fill=True, align="C")
        self.ln()
        self.set_text_color(*NAVY)
        self.set_font(FONT, "", 8.5)
        for number, row in enumerate(rows):
            if self.get_y() > self.h - 24:
                self.add_page()
            fill = number % 2 == 1
            self.set_fill_color(*PANEL)
            color = colors[number] if colors else None
            for value, width in zip(row, widths):
                self.cell(width, 6.5, _clean(value), border=0, fill=fill, align="C")
            if color:
                self.set_fill_color(*color)
                edge = self.w - self.r_margin - 1 if self.rtl else self.l_margin
                self.rect(edge, self.get_y(), 1, 6.5, "F")
            self.ln()


def _month_name(month: str, lang: str) -> str:
    try:
        moment = datetime.strptime(month, "%Y-%m")
    except ValueError:
        return month
    names = texts.AR_MONTHS if lang == "ar" else texts.EN_MONTHS
    return f"{names[moment.month - 1]} {moment.year}"


def _number(value) -> str:
    if value is None or value == "":
        return "-"
    if isinstance(value, float):
        return f"{value:,.3f}".rstrip("0").rstrip(".") if abs(value) < 1000 else f"{value:,.0f}"
    return str(value)


def _status(row: dict, lang: str) -> str:
    if row.get("status") == "late":
        return _w("late_by", lang, h=row.get("late_hours", 0))
    return _w("on_time", lang)


def _klass(row: dict, lang: str) -> str:
    value = row.get("energy_class", "")
    return CLASS_AR.get(value, value) if lang == "ar" else value


def write_plan_pdf(plan_id: str, plan: dict, path: str | Path, lang: str | None = None) -> Path:
    """One plan: key figures, savings, orders by name, and the machine schedule."""
    lang = lang or texts.default_language()
    path = Path(path)
    now = datetime.now()
    pdf = _Report(
        f"{_w('plan_title', lang)} {plan_id}",
        f"{_w('generated', lang)} {texts.when(now.replace(second=0, microsecond=0), lang)}",
        lang,
    )
    totals = plan.get("totals", {})
    pdf.tiles([
        (_w("solar", lang), f"{_number(totals.get('solar_kwh', 0))} kWh"),
        (_w("grid", lang), f"{_number(totals.get('grid_kwh', 0))} kWh"),
        (_w("cost", lang), f"{_number(totals.get('cost_jod', 0))} {_w('jod', lang)}"),
        (_w("co2", lang), f"{_number(totals.get('co2_kg', 0))} {_w('kg', lang)}"),
        (_w("on_time", lang), str(totals.get("on_time", 0))),
        (_w("late", lang), str(totals.get("late", 0))),
    ])

    comparison = plan.get("comparison")
    if comparison:
        saved = comparison["saved"]
        pdf.paragraph(_w("vs_traditional", lang), size=9, color=MUTED)
        pdf.tiles([
            (_w("saved_cost", lang), f"{_number(saved['cost_jod'])} {_w('jod', lang)}"),
            (_w("saved_percent", lang), f"{comparison.get('saved_percent', {}).get('cost_jod', 0)}%"),
            (_w("saved_co2", lang), f"{_number(saved['co2_kg'])} {_w('kg', lang)}"),
            (_w("saved_grid", lang), f"{_number(saved['grid_kwh'])} kWh"),
        ], accent=GREEN)
    if plan.get("option_description"):
        pdf.paragraph(f"{_w('option', lang)}: {plan['option_description']}", size=9, color=MUTED)
    if plan.get("shift"):
        pdf.paragraph(f"{_w('shift', lang)}: {plan['shift']}", size=9, color=MUTED)

    jobs = plan.get("jobs", [])
    machines_of: dict[str, list[str]] = {}
    for job in jobs:
        machines_of.setdefault(job["order_id"], [])
        if job["machine_id"] not in machines_of[job["order_id"]]:
            machines_of[job["order_id"]].append(job["machine_id"])
    names = {row["id"]: row.get("name") or row["id"] for row in plan.get("orders", [])}
    for job in jobs:
        names.setdefault(job["order_id"], job.get("order_name") or job["order_id"])

    orders = plan.get("orders", [])
    if orders:
        pdf.heading(_w("orders", lang))
        pdf.table(
            [_w(k, lang) for k in ("order", "units", "machine", "start", "finish", "deadline", "status", "class", "cost_short")],
            [
                [
                    names[row["id"]], row.get("units"), ", ".join(machines_of.get(row["id"], [])),
                    texts.short(row.get("start_at"), lang),
                    texts.short(row.get("finish_at"), lang), texts.short(row.get("deadline"), lang),
                    _status(row, lang), _klass(row, lang), _number(row.get("cost_jod")),
                ]
                for row in orders
            ],
            [30, 12, 13, 24, 24, 24, 18, 11, 12],
            [RED if row.get("status") == "late" else GREEN for row in orders],
        )
        pdf.paragraph(_w("classes", lang), size=8, color=MUTED)

    infeasible = plan.get("infeasible", [])
    if infeasible:
        pdf.heading(_w("cannot", lang))
        for item in infeasible:
            pdf.paragraph(f"• {item.get('name') or names.get(item['order_id'], item['order_id'])}: {item['reason']}",
                          size=9, color=RED)

    if jobs:
        pdf.heading(_w("jobs", lang))
        pdf.table(
            [_w(k, lang) for k in ("machine", "order", "units", "time")],
            [
                [job["machine_id"], names.get(job["order_id"], job["order_id"]), job.get("units"),
                 texts.short_span(job["start_at"], job["end_at"], lang)]
                for job in sorted(jobs, key=lambda j: (j["machine_id"], j["start_at"]))
            ],
            [16, 40, 16, 60],
        )

    path.parent.mkdir(parents=True, exist_ok=True)
    pdf.output(str(path))
    return path


def write_monthly_pdf(
    summary: dict,
    header: list[str],
    rows: list[list],
    total_row: list,
    path: str | Path,
    lang: str | None = None,
) -> Path:
    """The monthly report: energy, cost, CO2, on-time delivery, and savings.

    ``rows`` follow the CSV header of the monthly report (plan_id, status,
    orders, on_time, late, solar_kwh, grid_kwh, cost_jod, co2_kg,
    baseline_cost_jod, saved_cost_jod, saved_co2_kg).
    """
    lang = lang or texts.default_language()
    path = Path(path)
    now = datetime.now()
    pdf = _Report(
        f"{_w('monthly_title', lang)} · {_month_name(summary['month'], lang)}",
        f"{_w('generated', lang)} {texts.when(now.replace(second=0, microsecond=0), lang)}",
        lang,
    )
    totals = summary["totals"]
    percent = summary.get("on_time_percent")
    pdf.tiles([
        (_w("solar", lang), f"{_number(totals['solar_kwh'])} kWh"),
        (_w("grid", lang), f"{_number(totals['grid_kwh'])} kWh"),
        (_w("cost", lang), f"{_number(totals['cost_jod'])} {_w('jod', lang)}"),
        (_w("co2", lang), f"{_number(totals['co2_kg'])} {_w('kg', lang)}"),
        (_w("compliance", lang), f"{percent}%" if percent is not None else "-"),
    ])
    saved = summary.get("saved_vs_baseline")
    if saved:
        pdf.paragraph(_w("vs_traditional", lang), size=9, color=MUTED)
        pdf.tiles([
            (_w("saved_cost", lang), f"{_number(saved['cost_jod'])} {_w('jod', lang)}"),
            (_w("saved_co2", lang), f"{_number(saved['co2_kg'])} {_w('kg', lang)}"),
            (_w("saved_grid", lang), f"{_number(saved['grid_kwh'])} kWh"),
        ], accent=GREEN)

    pdf.heading(_w("plans", lang))
    if rows:
        index = {name: number for number, name in enumerate(header)}

        def pick(row: list, key: str):
            return row[index[key]] if key in index and index[key] < len(row) else ""

        table_rows = [
            [pick(row, "plan_id"), pick(row, "orders"), pick(row, "on_time"), pick(row, "late"),
             _number(pick(row, "solar_kwh")), _number(pick(row, "grid_kwh")),
             _number(pick(row, "cost_jod")), _number(pick(row, "co2_kg")),
             _number(pick(row, "saved_cost_jod"))]
            for row in rows
        ]
        total = [_w("total", lang)] + [
            _number(pick(total_row, key)) if key not in ("orders", "on_time", "late") else pick(total_row, key)
            for key in ("orders", "on_time", "late", "solar_kwh", "grid_kwh", "cost_jod", "co2_kg", "saved_cost_jod")
        ]
        pdf.table(
            [_w("plan", lang), _w("orders", lang), _w("on_time", lang), _w("late", lang),
             _w("col_solar", lang), _w("col_grid", lang), _w("col_cost", lang), _w("col_co2", lang),
             _w("col_saved", lang)],
            [*table_rows, total],
            [24, 12, 12, 12, 16, 16, 16, 14, 16],
        )
    else:
        pdf.paragraph(_w("no_plans", lang))

    deliveries = summary.get("deliveries") or []
    if deliveries:
        pdf.heading(_w("deliveries", lang))
        pdf.table(
            [_w(k, lang) for k in ("order", "units", "finish", "deadline", "status")],
            [
                [d["name"], d["units"], texts.short(d["finish_at"], lang), texts.short(d["deadline"], lang),
                 _status(d, lang)]
                for d in deliveries
            ],
            [34, 14, 34, 34, 20],
            [RED if d.get("status") == "late" else GREEN for d in deliveries],
        )

    path.parent.mkdir(parents=True, exist_ok=True)
    pdf.output(str(path))
    return path
