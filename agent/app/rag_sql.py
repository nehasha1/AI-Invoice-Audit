"""Structured SQL routing for RAG questions."""

from . import db


def answer_with_sql(question: str, invoice_id: str | None = None) -> str | None:
    """Return a database answer for supported question shapes, otherwise None."""

    q = question.lower()
    wanted = next((word for word in ("approve", "review", "reject") if word in q), None)

    if "how many" in q:
        counts = db.count_by_recommendation(invoice_id)
        return (
            "Invoices by recommendation: "
            + ", ".join(f"{c['recommendation']}: {c['n']}" for c in counts)
            + "."
        )

    if wanted and "why" not in q and any(w in q for w in ("which", "list", "show")):
        rows = db.list_by_recommendation(wanted, invoice_id)
        return (
            "\n".join(
                f"{r['invoice_number'] or r['file']} - {r['vendor_name']} - {r['total_amount']} {r['currency']}"
                for r in rows
            )
            or f"No invoices have the recommendation '{wanted}'."
        )

    if "total" in q and "vendor" in q:
        return "\n".join(
            f"{r['vendor_name']}: {r['total']} {r['currency']} ({r['invoices']} invoice(s))"
            for r in db.totals_by_vendor(invoice_id)
        )

    return None
