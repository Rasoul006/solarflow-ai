"""PDF reports for SolarFlow AI.

The agent writes every report as a CSV (for spreadsheets) and as a PDF (for
reading and sharing). Every number in a PDF is copied from a plan or a
summary that Python already computed; this module only lays it out.

Uses fpdf2 (pure Python, no system dependencies). Text is kept to plain
Latin-1 so the built-in Helvetica font can print it.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from fpdf import FPDF

SIMULATION_NOTE = (
    "Simulation: synthetic factory, orders and machines; real Open-Meteo solar "
    "forecast, published EMRC time-of-use tariff and Ministry of Environment "
    "emission factor. These are planned figures, not metered factory savings."
)


def _text(value) -> str:
    """Plain Latin-1 text for the built-in PDF font."""
    text = "" if value is None else str(value)
    text = text.replace("CO₂", "CO2").replace("₂", "2").replace("–", "-").replace("—", "-")
    return text.encode("latin-1", "replace").decode("latin-1")


class _Report(FPDF):
    def __init__(self, title: str) -> None:
        super().__init__(orientation="P", unit="mm", format="A4")
        self.report_title = title
        self.set_auto_page_break(auto=True, margin=15)
        self.add_page()

    def header(self) -> None:
        self.set_font("Helvetica", "B", 14)
        self.cell(0, 8, _text(f"SolarFlow AI - {self.report_title}"), new_x="LMARGIN", new_y="NEXT")
        self.set_font("Helvetica", "", 8)
        self.cell(
            0, 5, _text(f"Generated {datetime.now():%Y-%m-%d %H:%M}"),
            new_x="LMARGIN", new_y="NEXT",
        )
        self.ln(2)

    def footer(self) -> None:
        self.set_y(-12)
        self.set_font("Helvetica", "I", 7)
        self.cell(0, 5, _text(f"Page {self.page_no()}"), align="C")

    def heading(self, text: str) -> None:
        self.ln(2)
        self.set_font("Helvetica", "B", 11)
        self.cell(0, 7, _text(text), new_x="LMARGIN", new_y="NEXT")

    def line_text(self, text: str, size: int = 9) -> None:
        self.set_font("Helvetica", "", size)
        self.multi_cell(0, 5, _text(text), new_x="LMARGIN", new_y="NEXT")

    def key_values(self, pairs: list[tuple[str, object]]) -> None:
        self.set_font("Helvetica", "", 9)
        for key, value in pairs:
            self.set_font("Helvetica", "B", 9)
            self.cell(60, 5, _text(key))
            self.set_font("Helvetica", "", 9)
            # Long values (an option's description) wrap inside the column.
            self.multi_cell(0, 5, _text(value), new_x="LMARGIN", new_y="NEXT")

    def table(self, header: list[str], rows: list[list], widths: list[float] | None = None) -> None:
        usable = self.w - self.l_margin - self.r_margin
        if widths is None:
            widths = [usable / len(header)] * len(header)
        self.set_font("Helvetica", "B", 7)
        self.set_fill_color(230, 236, 245)
        for title, width in zip(header, widths):
            self.cell(width, 6, _text(title), border=1, fill=True)
        self.ln()
        self.set_font("Helvetica", "", 7)
        for row in rows:
            if self.get_y() > self.h - 20:
                self.add_page()
            for value, width in zip(row, widths):
                self.cell(width, 5, _text(value), border=1)
            self.ln()


def write_plan_pdf(plan_id: str, plan: dict, path: str | Path) -> Path:
    """Write one plan: totals, savings against the baseline, orders, jobs."""
    path = Path(path)
    pdf = _Report(f"Plan {plan_id}")
    totals = plan.get("totals", {})

    pdf.heading("Summary")
    pairs = [
        ("Orders planned", len(plan.get("orders", []))),
        ("Jobs", len(plan.get("jobs", []))),
        ("Solar energy used", f"{totals.get('solar_kwh', 0)} kWh"),
        ("Grid energy", f"{totals.get('grid_kwh', 0)} kWh"),
        ("Grid cost", f"{totals.get('cost_jod', 0)} JOD"),
        ("Emissions", f"{totals.get('co2_kg', 0)} kg CO2e"),
        ("On time / late", f"{totals.get('on_time', 0)} / {totals.get('late', 0)}"),
    ]
    if "class_a" in totals:
        pairs.append((
            "Classes A / B / C",
            f"{totals['class_a']} / {totals['class_b']} / {totals['class_c']}",
        ))
    if plan.get("option_description"):
        pairs.append(("Option", plan["option_description"]))
    if plan.get("shift"):
        pairs.append(("Shift", plan["shift"]))
    if plan.get("engine"):
        pairs.append(("Scheduling engine", plan["engine"]))
    if plan.get("tariff_class"):
        pairs.append(("Tariff class", plan["tariff_class"]))
    pdf.key_values(pairs)

    comparison = plan.get("comparison")
    if comparison:
        pdf.heading("Against the baseline (earliest deadline first, no optimisation)")
        base = comparison["baseline_totals"]
        saved = comparison["saved"]
        percent = comparison.get("saved_percent", {})
        pdf.table(
            ["", "Grid kWh", "Cost JOD", "CO2 kg"],
            [
                ["Baseline", base["grid_kwh"], base["cost_jod"], base["co2_kg"]],
                ["This plan", totals.get("grid_kwh"), totals.get("cost_jod"), totals.get("co2_kg")],
                ["Saved", saved["grid_kwh"], saved["cost_jod"], saved["co2_kg"]],
                ["Saved %", percent.get("grid_kwh", ""), percent.get("cost_jod", ""), percent.get("co2_kg", "")],
            ],
        )

    orders = plan.get("orders", [])
    if orders:
        pdf.heading("Orders")
        pdf.table(
            ["Order", "Units", "Deadline", "Finish", "Status", "Class", "Solar kWh", "Grid kWh", "Cost JOD", "CO2 kg"],
            [
                [
                    row.get("id"), row.get("units"), row.get("deadline"), row.get("finish_at"),
                    row.get("status"), row.get("energy_class", ""), row.get("solar_kwh"),
                    row.get("grid_kwh"), row.get("cost_jod"), row.get("co2_kg"),
                ]
                for row in orders
            ],
            [16, 12, 25, 25, 16, 11, 19, 19, 19, 18],
        )

    infeasible = plan.get("infeasible", [])
    if infeasible:
        pdf.heading("Cannot meet deadline (not in this plan)")
        for item in infeasible:
            pdf.line_text(f"- {item['order_id']}: {item['reason']}")

    jobs = plan.get("jobs", [])
    if jobs:
        pdf.heading("Jobs")
        pdf.table(
            ["Machine", "Order", "Units", "Start", "End"],
            [
                [job.get("machine_id"), job.get("order_id"), job.get("units"), job.get("start_at"), job.get("end_at")]
                for job in jobs
            ],
        )

    pdf.ln(3)
    pdf.line_text(SIMULATION_NOTE, size=7)
    path.parent.mkdir(parents=True, exist_ok=True)
    pdf.output(str(path))
    return path


def write_monthly_pdf(
    summary: dict,
    header: list[str],
    rows: list[list],
    total_row: list,
    path: str | Path,
) -> Path:
    """Write the monthly report: energy, cost, CO2, deadlines, savings."""
    path = Path(path)
    pdf = _Report(f"Monthly report {summary['month']}")
    totals = summary["totals"]

    pdf.heading("Month at a glance")
    on_time_percent = summary.get("on_time_percent")
    pdf.key_values([
        ("Approved plans", summary["approved_plans"]),
        ("Planned deliveries", summary["planned_deliveries"]),
        ("Deadline compliance", f"{on_time_percent}%" if on_time_percent is not None else "-"),
        ("Solar energy used", f"{totals['solar_kwh']} kWh"),
        ("Grid energy", f"{totals['grid_kwh']} kWh"),
        ("Grid cost", f"{totals['cost_jod']} JOD"),
        ("Emissions", f"{totals['co2_kg']} kg CO2e"),
    ])
    saved = summary.get("saved_vs_baseline")
    if saved:
        pdf.heading("Saved against the baseline")
        pdf.key_values([
            ("Grid energy avoided", f"{saved['grid_kwh']} kWh"),
            ("Cost saved", f"{saved['cost_jod']} JOD"),
            ("Emissions avoided", f"{saved['co2_kg']} kg CO2e"),
        ])

    pdf.heading("Plans")
    if rows:
        pdf.table(
            header,
            [*rows, total_row],
            [22, 15, 11, 12, 9, 16, 16, 15, 15, 18, 16, 15],
        )
    else:
        pdf.line_text("No approved plans started in this month.")

    pdf.ln(3)
    pdf.line_text(summary.get("note", ""), size=8)
    pdf.line_text(SIMULATION_NOTE, size=7)
    path.parent.mkdir(parents=True, exist_ok=True)
    pdf.output(str(path))
    return path
