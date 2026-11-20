"""LangGraph invoice workflow:

extract -> translate -> parse -> validate_data -> validate_erp -> report -> index.

Re-validation after a human correction re-runs the last four steps on the corrected values (no re-extraction)."""

import logging
from pathlib import Path
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from . import db
from .extractor import extract_text
from .parser import parse_invoice
from .rag import index_invoice
from .reporter import build_report, decide_recommendation
from .translator import translate_to_english
from .validator import check_against_erp, check_invoice_data

log = logging.getLogger("agent.graph")

_graph = None

_revalidate_graph = None


class InvoiceState(TypedDict, total=False):
    invoice_id: str

    file_path: str

    file_type: str

    raw_text: str

    language: str

    translated_text: str


def extract(state: InvoiceState) -> dict:

    text, method = extract_text(Path(state["file_path"]), state["file_type"])

    db.save_raw_text(
        state["invoice_id"], method, text
    )  # saved at once: OCR never has to be repeated

    log.info("extracted %s method=%s chars=%d", state["invoice_id"], method, len(text))

    return {"raw_text": text}


def translate(state: InvoiceState) -> dict:

    language, translated, confidence = translate_to_english(state["raw_text"])

    db.save_translation(state["invoice_id"], language, translated, confidence)

    log.info(
        "translated %s language=%s confidence=%.2f",
        state["invoice_id"],
        language,
        confidence,
    )

    return {"language": language, "translated_text": translated}


def parse(state: InvoiceState) -> dict:

    invoice = db.get_invoice(state["invoice_id"])

    subject = ((invoice["extracted_raw"] or {}).get("email") or {}).get("subject")

    parsed = parse_invoice(state["translated_text"], subject)

    db.save_parsed_invoice(state["invoice_id"], parsed)

    log.info(
        "parsed %s number=%s po=%s lines=%d",
        state["invoice_id"],
        parsed.invoice_number,
        parsed.po_number,
        len(parsed.line_items),
    )

    return {}


def validate_data(state: InvoiceState) -> dict:

    invoice_id = state["invoice_id"]

    db.clear_discrepancies(invoice_id)  # a validation run replaces the previous result

    invoice, lines = db.get_effective_invoice(invoice_id)

    found = check_invoice_data(invoice, lines)

    db.add_discrepancies(invoice_id, found)

    log.info("data validation %s: %d discrepancies", invoice_id, len(found))

    return {}


def validate_erp(state: InvoiceState) -> dict:

    invoice_id = state["invoice_id"]

    invoice, lines = db.get_effective_invoice(invoice_id)

    found, vendor_id = check_against_erp(invoice, lines)

    db.add_discrepancies(invoice_id, found)

    if vendor_id:
        db.merge_extracted_raw(invoice_id, {"vendor_id": vendor_id})

    log.info("ERP validation %s: %d discrepancies", invoice_id, len(found))

    return {}


def report(state: InvoiceState) -> dict:

    invoice_id = state["invoice_id"]

    invoice, lines = db.get_effective_invoice(invoice_id)

    found = db.get_discrepancies(invoice_id)

    recommendation, status = decide_recommendation(invoice, found)

    data, html = build_report(invoice, lines, found, recommendation, status)

    db.save_report(invoice_id, recommendation, status, data, html)

    log.info("report %s: %s (%s)", invoice_id, recommendation, status)

    return {}


def index(state: InvoiceState) -> dict:

    index_invoice(state["invoice_id"])

    return {}


def compile_workflow(steps: list, checkpointer):
    """A straight line of steps: first -> ... -> last."""

    graph = StateGraph(InvoiceState)

    for name, function in steps:
        graph.add_node(name, function)

    names = [name for name, _ in steps]

    graph.add_edge(START, names[0])

    for current, following in zip(names, names[1:]):
        graph.add_edge(current, following)

    graph.add_edge(names[-1], END)

    return graph.compile(checkpointer=checkpointer)


def build_invoice_graph(checkpointer) -> None:

    global _graph, _revalidate_graph

    checking = [
        ("validate_data", validate_data),
        ("validate_erp", validate_erp),
        ("report", report),
        ("index", index),
    ]

    _graph = compile_workflow(
        [("extract", extract), ("translate", translate), ("parse", parse)] + checking,
        checkpointer,
    )

    _revalidate_graph = compile_workflow(checking, checkpointer)


def process_invoice(invoice_id: str, path: Path, file_type: str) -> None:
    """Run the workflow for one registered invoice; any failure is recorded on its audit row."""

    try:
        _graph.invoke(
            {"invoice_id": invoice_id, "file_path": str(path), "file_type": file_type},
            config={"configurable": {"thread_id": invoice_id}},
        )

        db.set_status(invoice_id, "completed")

    except Exception as exc:
        log.exception("invoice %s failed", invoice_id)

        db.set_status(invoice_id, "failed", f"{type(exc).__name__}: {exc}")


def revalidate_invoice(invoice_id: str, corrections: list[dict]) -> dict:
    """Store the human corrections (INSERT only), then re-run validation, report and index on the corrected values.

    Raises ValueError for a correction that is not valid."""

    db.set_status(invoice_id, "processing")
    feedback_ids: list[int] = []

    try:
        if corrections:
            feedback_ids = db.add_feedback(invoice_id, corrections)

        _revalidate_graph.invoke(
            {"invoice_id": invoice_id},
            config={"configurable": {"thread_id": f"{invoice_id}-revalidate"}},
        )
    except Exception as exc:
        db.set_status(
            invoice_id, "failed", f"revalidation: {type(exc).__name__}: {exc}"
        )
        raise

    db.mark_revalidated(feedback_ids)
    db.set_status(invoice_id, "completed")

    invoice = db.get_invoice(invoice_id)

    return {
        "recommendation": invoice["recommendation"],
        "validation_status": invoice["validation_status"],
        "discrepancies": len(db.get_discrepancies(invoice_id)),
    }
