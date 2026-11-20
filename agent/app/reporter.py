"""Reporting agent: the recommendation (deterministic), plus the JSON and HTML reports."""

import html
import json
import logging

from .llm import ask_llm, load_prompt
from .settings import settings
from .validator import RULES

log = logging.getLogger("agent.reporter")

AUTO_APPROVE_CONFIDENCE = float(
    RULES["validation_policies"]["auto_approve_confidence_threshold"]
)


def decide_recommendation(invoice: dict, found: list[dict]) -> tuple[str, str]:
    """Returns (recommendation, validation_status).

    reject: a critical discrepancy (currency not accepted or not the PO's, PO not in the ERP)

    review: any other discrepancy, or a translation we are not confident enough in

    approve: nothing found"""

    if any(d["severity"] == "critical" for d in found):
        return "reject", "failed"

    if found:
        return "review", "partial"

    if float(invoice["translation_confidence"] or 0) < AUTO_APPROVE_CONFIDENCE:
        return "review", "passed"

    return "approve", "passed"


def write_summary(facts: dict) -> str:

    prompt = load_prompt("report")

    user = prompt["user"].replace(
        "{report}", json.dumps(facts, default=str, ensure_ascii=False)
    )

    try:
        return ask_llm(settings.model_reasoning, prompt["system"], user, max_tokens=300)

    except (
        Exception
    ) as exc:  # the narrative is a convenience; the audit result must not depend on it
        log.warning("report summary unavailable: %s", exc)

        return "Summary unavailable."


def build_report(
    invoice: dict,
    lines: list[dict],
    found: list[dict],
    recommendation: str,
    status: str,
) -> tuple[dict, str]:
    """Returns (report as JSON-safe dict, report as HTML)."""

    fields = (
        "invoice_number",
        "invoice_date",
        "vendor_name",
        "po_number",
        "currency",
        "tax_amount",
        "total_amount",
        "source_language",
        "translation_confidence",
    )

    report = {
        "invoice": {name: invoice[name] for name in fields},
        "line_items": [
            {
                k: line[k]
                for k in (
                    "line_number",
                    "item_code",
                    "description",
                    "quantity",
                    "unit_price",
                    "line_total",
                )
            }
            for line in lines
        ],
        "discrepancies": [
            {
                k: d[k]
                for k in (
                    "field_name",
                    "line_number",
                    "invoice_value",
                    "erp_value",
                    "deviation_pct",
                    "severity",
                )
            }
            for d in found
        ],
        "discrepancy_summary": {
            s: sum(d["severity"] == s for d in found) for s in ("warning", "critical")
        },
        "missing_fields": [
            d["field_name"]
            + (f" (line {d['line_number']})" if d["line_number"] else "")
            for d in found
            if d["invoice_value"] is None and d["erp_value"] is None
        ],
        "translation_confidence": invoice["translation_confidence"],
        "recommendation": recommendation,
        "validation_status": status,
    }

    report["summary"] = write_summary(report)

    report = json.loads(
        json.dumps(report, default=str)
    )  # Decimal and date become strings

    return report, render_html(report)


def table(headers: list[str], rows: list[list]) -> str:

    head = "".join(f"<th>{html.escape(h)}</th>" for h in headers)

    body = "".join(
        "<tr>"
        + "".join(f"<td>{html.escape('' if c is None else str(c))}</td>" for c in row)
        + "</tr>"
        for row in rows
    )

    return f"<table border='1' cellpadding='4' style='border-collapse:collapse'><tr>{head}</tr>{body}</table>"


def render_html(report: dict) -> str:

    invoice = report["invoice"]

    colour = {"approve": "#2e7d32", "review": "#ef6c00", "reject": "#c62828"}[
        report["recommendation"]
    ]

    parts = [
        f"<h2>Invoice {html.escape(invoice['invoice_number'] or '(no number)')} - {html.escape(invoice['vendor_name'] or '')}</h2>",
        f"<p style='font-size:1.3em'>Recommendation: <b style='color:{colour}'>{report['recommendation'].upper()}</b>"
        f" (validation: {report['validation_status']})</p>",
        f"<p>{html.escape(report['summary'])}</p>",
        "<h3>Invoice</h3>"
        + table(["Field", "Value"], [[k, v] for k, v in invoice.items()]),
        "<h3>Line items</h3>"
        + table(
            ["#", "Item code", "Description", "Qty", "Unit price", "Total"],
            [list(line.values()) for line in report["line_items"]],
        ),
        "<h3>Discrepancies</h3>"
        + (
            table(
                [
                    "Field",
                    "Line",
                    "Invoice value",
                    "ERP value",
                    "Deviation %",
                    "Severity",
                ],
                [list(d.values()) for d in report["discrepancies"]],
            )
            if report["discrepancies"]
            else "<p>None found.</p>"
        ),
        "<h3>Missing fields</h3><p>"
        + (html.escape(", ".join(report["missing_fields"])) or "None")
        + "</p>",
        f"<p>Translation confidence: {html.escape(str(report['translation_confidence']))}</p>",
    ]

    return "\n".join(parts)


def report_as_text(report: dict) -> str:
    """Plain text of a report, used to index it for question answering."""

    lines = [
        f"Report for invoice {report['invoice']['invoice_number']} from {report['invoice']['vendor_name']}.",
        f"Recommendation: {report['recommendation']}. Validation: {report['validation_status']}.",
        report["summary"],
    ]

    for d in report["discrepancies"]:
        line = f" on line {d['line_number']}" if d["line_number"] else ""

        lines.append(
            f"Discrepancy ({d['severity']}) in {d['field_name']}{line}: invoice value {d['invoice_value']}, "
            f"ERP value {d['erp_value']}, deviation {d['deviation_pct']}%."
        )

    if report["missing_fields"]:
        lines.append("Missing fields: " + ", ".join(report["missing_fields"]) + ".")

    return "\n".join(lines)
