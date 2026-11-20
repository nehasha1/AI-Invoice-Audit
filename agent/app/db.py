"""PostgreSQL access: connection pools and every SQL statement the agent runs (one function per operation)."""

import re
import uuid
from datetime import date
from decimal import Decimal

from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from .settings import settings


def conninfo(**extra) -> str:

    return make_conninfo(
        host=settings.db_host,
        port=settings.db_port,
        dbname=settings.db_name,
        user=settings.db_user,
        password=settings.db_password,
        connect_timeout=5,
        **extra,
    )


def open_pool() -> ConnectionPool:

    pool = ConnectionPool(
        conninfo(), min_size=1, max_size=5, kwargs={"row_factory": dict_row}, open=False
    )

    pool.open(wait=True, timeout=30)

    return pool


def open_checkpoint_pool() -> ConnectionPool:
    """Pool for the LangGraph checkpointer: autocommit, tables created in schema `langgraph`."""

    pool = ConnectionPool(
        conninfo(options="-c search_path=langgraph"),
        min_size=1,
        max_size=3,
        open=False,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
    )

    pool.open(wait=True, timeout=30)

    return pool


pool: ConnectionPool | None = None  # set by main.py at startup
checkpoint_pool: ConnectionPool | None = None  # set by main.py at startup


def add_invoice(
    file_path: str,
    checksum: str,
    email_meta: dict | None = None,
    status: str = "processing",
    error: str | None = None,
) -> str | None:
    """Record a detected file. Returns the new invoice_id, or None if this content is already in the audit trail."""

    invoice_id = str(uuid.uuid4())

    extracted_raw = Jsonb({"email": email_meta}) if email_meta else None

    with pool.connection() as conn:
        row = conn.execute(
            """INSERT INTO audit.invoice_audit

                 (invoice_id, file_path, file_checksum, processing_status, error_message, extracted_raw, thread_id)

               VALUES (%s, %s, %s, %s, %s, %s, %s)

               ON CONFLICT (file_checksum) DO NOTHING RETURNING invoice_id""",
            (invoice_id, file_path, checksum, status, error, extracted_raw, invoice_id),
        ).fetchone()

    return str(row["invoice_id"]) if row else None


def save_raw_text(invoice_id: str, method: str, text: str) -> None:

    with pool.connection() as conn:
        conn.execute(
            "UPDATE audit.invoice_audit SET extraction_method = %s, raw_extracted_text = %s WHERE invoice_id = %s",
            (method, text, invoice_id),
        )


def save_translation(
    invoice_id: str, language: str, text: str, confidence: float
) -> None:

    with pool.connection() as conn:
        conn.execute(
            """UPDATE audit.invoice_audit

               SET source_language = %s, translated_text = %s, translation_confidence = %s WHERE invoice_id = %s""",
            (language[:8], text, round(confidence, 3), invoice_id),
        )


def set_status(invoice_id: str, status: str, error: str | None = None) -> None:

    with pool.connection() as conn:
        conn.execute(
            "UPDATE audit.invoice_audit SET processing_status = %s, error_message = %s, processed_at = now() "
            "WHERE invoice_id = %s",
            (status, error, invoice_id),
        )


def get_invoice(invoice_id: str) -> dict:

    with pool.connection() as conn:
        return conn.execute(
            "SELECT * FROM audit.invoice_audit WHERE invoice_id = %s", (invoice_id,)
        ).fetchone()


def get_invoice_by_checksum(checksum: str) -> dict | None:

    with pool.connection() as conn:
        return conn.execute(
            "SELECT invoice_id, processing_status FROM audit.invoice_audit WHERE file_checksum = %s",
            (checksum,),
        ).fetchone()


def get_line_items(invoice_id: str) -> list[dict]:

    with pool.connection() as conn:
        return conn.execute(
            "SELECT * FROM audit.invoice_line_items WHERE invoice_id = %s ORDER BY line_number",
            (invoice_id,),
        ).fetchall()


def save_parsed_invoice(invoice_id: str, parsed) -> None:
    """Typed columns + one row per line item; subtotal and tax rate go to extracted_raw (no column of their own)."""

    extras = {
        "subtotal": None if parsed.subtotal is None else str(parsed.subtotal),
        "tax_rate_percent": None
        if parsed.tax_rate_percent is None
        else str(parsed.tax_rate_percent),
    }

    with pool.connection() as conn:
        conn.execute(
            """UPDATE audit.invoice_audit

               SET invoice_number = %s, vendor_name = %s, po_number = %s, invoice_date = %s, currency = %s,

                   tax_amount = %s, total_amount = %s, extracted_raw = coalesce(extracted_raw, '{}'::jsonb) || %s

               WHERE invoice_id = %s""",
            (
                (parsed.invoice_number or None) and parsed.invoice_number[:64],
                (parsed.vendor_name or None) and parsed.vendor_name[:255],
                (parsed.po_number or None) and parsed.po_number[:64],
                parsed.invoice_date,
                parsed.currency,
                parsed.tax_amount,
                parsed.total_amount,
                Jsonb(extras),
                invoice_id,
            ),
        )

        conn.execute(
            "DELETE FROM audit.invoice_line_items WHERE invoice_id = %s", (invoice_id,)
        )

        for number, line in enumerate(parsed.line_items, start=1):
            conn.execute(
                """INSERT INTO audit.invoice_line_items

                     (invoice_id, line_number, item_code, description, quantity, unit_price, line_total)

                   VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                (
                    invoice_id,
                    number,
                    (line.item_code or None) and line.item_code[:64],
                    line.description,
                    line.quantity,
                    line.unit_price,
                    line.line_total,
                ),
            )


def merge_extracted_raw(invoice_id: str, extras: dict) -> None:

    with pool.connection() as conn:
        conn.execute(
            "UPDATE audit.invoice_audit SET extracted_raw = coalesce(extracted_raw, '{}'::jsonb) || %s "
            "WHERE invoice_id = %s",
            (Jsonb(extras), invoice_id),
        )


def clear_discrepancies(invoice_id: str) -> None:

    with pool.connection() as conn:
        conn.execute(
            "DELETE FROM audit.discrepancies WHERE invoice_id = %s", (invoice_id,)
        )


def add_discrepancies(invoice_id: str, items: list[dict]) -> None:

    limit = 9999.9999  # column is NUMERIC(8,4)

    with pool.connection() as conn:
        for item in items:
            deviation = item["deviation_pct"]

            if deviation is not None:
                deviation = max(-limit, min(limit, float(deviation)))

            conn.execute(
                """INSERT INTO audit.discrepancies

                     (invoice_id, field_name, line_number, invoice_value, erp_value, deviation_pct, severity)

                   VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                (
                    invoice_id,
                    item["field_name"],
                    item["line_number"],
                    item["invoice_value"],
                    item["erp_value"],
                    deviation,
                    item["severity"],
                ),
            )


def get_discrepancies(invoice_id: str) -> list[dict]:

    with pool.connection() as conn:
        return conn.execute(
            "SELECT * FROM audit.discrepancies WHERE invoice_id = %s ORDER BY id",
            (invoice_id,),
        ).fetchall()


def save_report(
    invoice_id: str,
    recommendation: str,
    status: str,
    report_json: dict,
    report_html: str,
) -> None:

    with pool.connection() as conn:
        conn.execute(
            """UPDATE audit.invoice_audit

               SET recommendation = %s, validation_status = %s, report_json = %s, report_html = %s

               WHERE invoice_id = %s""",
            (recommendation, status, Jsonb(report_json), report_html, invoice_id),
        )


# Fields a human may correct, with the converter for the text they type.


def currency_code(value: str) -> str:
    """Normalize a correction to a three-letter code without silently truncating it."""

    code = value.strip().upper()
    if not re.fullmatch(r"[A-Z]{3}", code):
        raise ValueError("currency must be a 3-letter ISO code")
    return code


HEADER_FIELDS = {
    "invoice_number": str,
    "vendor_name": str,
    "po_number": str,
    "invoice_date": date.fromisoformat,
    "currency": currency_code,
    "tax_amount": Decimal,
    "total_amount": Decimal,
}

LINE_FIELDS = {
    "item_code": str,
    "description": str,
    "quantity": Decimal,
    "unit_price": Decimal,
    "line_total": Decimal,
}


def convert_value(field: str, line_number: int | None, text: str):

    fields = HEADER_FIELDS if line_number is None else LINE_FIELDS

    if field not in fields:
        raise ValueError(f"'{field}' cannot be corrected")

    try:
        return fields[field](text.strip())

    except Exception:
        raise ValueError(f"'{text}' is not a valid value for {field}") from None


def add_feedback(invoice_id: str, corrections: list[dict]) -> list[int]:
    """A correction is always an INSERT; the original extracted value stays untouched in invoice_audit."""

    invoice = get_invoice(invoice_id)

    lines = {line["line_number"]: line for line in get_line_items(invoice_id)}

    rows = []

    for item in corrections:
        convert_value(
            item["field_name"], item["line_number"], item["corrected_value"]
        )  # validates before inserting

        source = (
            invoice if item["line_number"] is None else lines.get(item["line_number"])
        )

        if source is None:
            raise ValueError(f"line {item['line_number']} does not exist")

        original = source[item["field_name"]]

        rows.append(
            (
                invoice_id,
                item["field_name"],
                item["line_number"],
                None if original is None else str(original),
                item["corrected_value"],
                item["corrected_by"],
            )
        )

    with pool.connection() as conn:
        inserted_ids = []
        for row in rows:
            inserted = conn.execute(
                """INSERT INTO audit.human_feedback

                     (invoice_id, field_name, line_number, original_value, corrected_value, corrected_by)

                   VALUES (%s, %s, %s, %s, %s, %s) RETURNING id""",
                row,
            ).fetchone()
            inserted_ids.append(inserted["id"])

    return inserted_ids


def get_effective_invoice(invoice_id: str) -> tuple[dict, list[dict]]:
    """The invoice and its lines with the latest human correction of each field applied."""

    invoice, lines = get_invoice(invoice_id), get_line_items(invoice_id)

    by_number = {line["line_number"]: line for line in lines}

    with pool.connection() as conn:
        latest = conn.execute(
            """SELECT DISTINCT ON (field_name, line_number) field_name, line_number, corrected_value

               FROM audit.human_feedback WHERE invoice_id = %s

               ORDER BY field_name, line_number, corrected_at DESC, id DESC""",
            (invoice_id,),
        ).fetchall()

    for item in latest:
        target = (
            invoice
            if item["line_number"] is None
            else by_number.get(item["line_number"])
        )

        if target is not None:
            target[item["field_name"]] = convert_value(
                item["field_name"], item["line_number"], item["corrected_value"]
            )

    return invoice, lines


def mark_revalidated(feedback_ids: list[int]) -> None:

    if not feedback_ids:
        return

    with pool.connection() as conn:
        conn.execute(
            "UPDATE audit.human_feedback SET revalidated = TRUE WHERE id = ANY(%s)",
            (feedback_ids,),
        )


def count_by_recommendation(invoice_id: str | None = None) -> list[dict]:

    with pool.connection() as conn:
        if invoice_id:
            return conn.execute(
                "SELECT coalesce(recommendation, 'pending') AS recommendation, count(*) AS n "
                "FROM audit.invoice_audit WHERE processing_status = 'completed' AND invoice_id = %s "
                "GROUP BY 1 ORDER BY 1",
                (invoice_id,),
            ).fetchall()
        return conn.execute(
            "SELECT coalesce(recommendation, 'pending') AS recommendation, count(*) AS n "
            "FROM audit.invoice_audit WHERE processing_status = 'completed' GROUP BY 1 ORDER BY 1"
        ).fetchall()


def list_by_recommendation(
    recommendation: str, invoice_id: str | None = None
) -> list[dict]:

    with pool.connection() as conn:
        if invoice_id:
            return conn.execute(
                "SELECT invoice_number, vendor_name, total_amount, currency, regexp_replace(file_path, '.*/', '') AS file "
                "FROM audit.invoice_audit WHERE recommendation = %s AND invoice_id = %s ORDER BY file",
                (recommendation, invoice_id),
            ).fetchall()
        return conn.execute(
            "SELECT invoice_number, vendor_name, total_amount, currency, regexp_replace(file_path, '.*/', '') AS file "
            "FROM audit.invoice_audit WHERE recommendation = %s ORDER BY file",
            (recommendation,),
        ).fetchall()


def totals_by_vendor(invoice_id: str | None = None) -> list[dict]:

    with pool.connection() as conn:
        if invoice_id:
            return conn.execute(
                "SELECT vendor_name, currency, sum(total_amount) AS total, count(*) AS invoices "
                "FROM audit.invoice_audit WHERE total_amount IS NOT NULL AND invoice_id = %s "
                "GROUP BY 1, 2 ORDER BY 1",
                (invoice_id,),
            ).fetchall()
        return conn.execute(
            "SELECT vendor_name, currency, sum(total_amount) AS total, count(*) AS invoices "
            "FROM audit.invoice_audit WHERE total_amount IS NOT NULL GROUP BY 1, 2 ORDER BY 1"
        ).fetchall()
