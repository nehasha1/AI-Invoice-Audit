"""Validation agents (deterministic code): check_invoice_data (completeness and arithmetic against rules.yaml)

and check_against_erp (quantity, unit price and currency against the purchase order, via the mock-erp HTTP API only).




A discrepancy is a dict: field_name, line_number, invoice_value, erp_value, deviation_pct, severity.

"""

import unicodedata
from decimal import Decimal
from difflib import SequenceMatcher

import httpx
import yaml

from .settings import settings

with open(settings.config_dir / "rules.yaml", encoding="utf-8") as fh:
    RULES = yaml.safe_load(fh)


# rules.yaml uses its own field names; ours follow the audit schema.

RENAMED = {
    "invoice_no": "invoice_number",
    "vendor_id": "vendor_name",
    "qty": "quantity",
    "total": "line_total",
}

HEADER_REQUIRED = [RENAMED.get(f, f) for f in RULES["required_fields"]["header"]]

LINE_REQUIRED = [RENAMED.get(f, f) for f in RULES["required_fields"]["line_item"]]

PRICE_TOLERANCE = Decimal(str(RULES["tolerances"]["price_difference_percent"]))

QUANTITY_TOLERANCE = Decimal(str(RULES["tolerances"]["quantity_difference_percent"]))

TAX_TOLERANCE = Decimal(str(RULES["tolerances"]["tax_difference_percent"]))

ACCEPTED_CURRENCIES = RULES["accepted_currencies"]


LINE_TOTAL_TOLERANCE = Decimal(
    "0.01"
)  # rounding allowance for qty x price = line total

TOTAL_TOLERANCE = Decimal("0.05")  # rounding allowance for sum of lines + tax = total

VENDOR_NAME_MATCH = 0.85

DESCRIPTION_MATCH = 0.7


erp = httpx.Client(
    base_url=settings.erp_url, timeout=5, transport=httpx.HTTPTransport(retries=3)
)


VALIDATION_POLICIES = RULES.get("validation_policies", {})

if VALIDATION_POLICIES.get("missing_field_action") not in (None, "flag"):
    raise RuntimeError("Unsupported missing_field_action in rules.yaml")
if VALIDATION_POLICIES.get("total_mismatch_action") not in (None, "manual_review"):
    raise RuntimeError("Unsupported total_mismatch_action in rules.yaml")
if VALIDATION_POLICIES.get("invalid_currency_action") not in (None, "reject"):
    raise RuntimeError("Unsupported invalid_currency_action in rules.yaml")


REPORTING = RULES.get("reporting", {})
if REPORTING.get("report_format") not in (None, "HTML"):
    raise RuntimeError("Unsupported report_format in rules.yaml")


def discrepancy(
    field,
    invoice_value=None,
    erp_value=None,
    deviation=None,
    severity="warning",
    line=None,
) -> dict:

    return {
        "field_name": field,
        "line_number": line,
        "severity": severity,
        "deviation_pct": deviation,
        "invoice_value": None if invoice_value is None else str(invoice_value),
        "erp_value": None if erp_value is None else str(erp_value),
    }


def deviation_pct(actual: Decimal, expected: Decimal) -> Decimal | None:

    return round((actual - expected) / expected * 100, 4) if expected else None


def check_invoice_data(invoice: dict, lines: list[dict]) -> list[dict]:
    """Completeness, line arithmetic, total, tax and currency checks. Nothing here calls the ERP."""

    found = []

    for field in HEADER_REQUIRED:
        if invoice.get(field) in (None, ""):
            found.append(discrepancy(field))

    for line in lines:
        number = line["line_number"]

        for field in LINE_REQUIRED:
            if line.get(field) in (None, ""):
                found.append(discrepancy(field, line=number))

        qty, price, total = line["quantity"], line["unit_price"], line["line_total"]

        if (
            None not in (qty, price, total)
            and abs(qty * price - total) > LINE_TOTAL_TOLERANCE
        ):
            found.append(
                discrepancy(
                    "line_total",
                    total,
                    qty * price,
                    deviation_pct(total, qty * price),
                    line=number,
                )
            )

    line_sum = sum(
        (line["line_total"] for line in lines if line["line_total"] is not None),
        Decimal(0),
    )

    tax, total = invoice["tax_amount"], invoice["total_amount"]

    if lines and total is not None:
        expected_total = line_sum + (tax or 0)

        if abs(expected_total - total) > TOTAL_TOLERANCE:
            found.append(
                discrepancy(
                    "total_amount",
                    total,
                    expected_total,
                    deviation_pct(total, expected_total),
                )
            )

    rate = (invoice["extracted_raw"] or {}).get("tax_rate_percent")

    if rate and tax is not None and line_sum:
        expected_tax = line_sum * Decimal(rate) / 100

        deviation = deviation_pct(tax, expected_tax)

        if deviation is not None and abs(deviation) > TAX_TOLERANCE:
            found.append(
                discrepancy("tax_amount", tax, round(expected_tax, 2), deviation)
            )

    if invoice["currency"] and invoice["currency"].strip() not in ACCEPTED_CURRENCIES:
        found.append(
            discrepancy(
                "currency",
                invoice["currency"],
                ", ".join(ACCEPTED_CURRENCIES),
                severity="critical",
            )
        )

    return found


def normalize(text: str | None) -> str:

    plain = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()

    return " ".join("".join(c.lower() if c.isalnum() else " " for c in plain).split())


def similarity(a: str | None, b: str | None) -> float:

    return SequenceMatcher(None, normalize(a), normalize(b)).ratio()


def match_po_line(line: dict, po_lines: list[dict]) -> dict | None:
    """Match by exact item code first, then fall back to a sufficiently similar description."""

    code = normalize(line.get("item_code"))

    if code:
        exact_match = next(
            (p for p in po_lines if normalize(p["item_code"]) == code), None
        )
        if exact_match:
            return exact_match

    # An extracted code can be wrong even when the description is usable.
    # Fall back to description matching so quantity/price checks still run;
    # the bad code is separately reported by the SKU lookup below.
    description = line.get("description")
    if not normalize(description):
        return None

    best = max(
        po_lines,
        key=lambda p: similarity(description, p["description"]),
        default=None,
    )

    if best and similarity(description, best["description"]) >= DESCRIPTION_MATCH:
        return best

    return None


def erp_get(path: str) -> dict | None:
    """None when the ERP answers 404. Any other failure raises, so an invoice is never approved blindly."""

    response = erp.get(path)

    if response.status_code == 404:
        return None

    response.raise_for_status()

    return response.json()


def check_against_erp(
    invoice: dict, lines: list[dict]
) -> tuple[list[dict], str | None]:
    """Returns (discrepancies, vendor_id from the ERP)."""

    po_number = invoice["po_number"]

    if not po_number:
        return [
            discrepancy("po_number")
        ], None  # cannot look the PO up: flagged, not guessed

    po = erp_get(f"/po/{po_number}")

    if po is None:
        return [discrepancy("po_number", po_number, severity="critical")], None

    found = []

    vendor = erp_get(f"/vendor/{po['vendor_id']}")

    if (
        vendor
        and invoice["vendor_name"]
        and similarity(invoice["vendor_name"], vendor["vendor_name"])
        < VENDOR_NAME_MATCH
    ):
        found.append(
            discrepancy("vendor_name", invoice["vendor_name"], vendor["vendor_name"])
        )

    po_currencies = {p["currency"] for p in po["line_items"]}

    invoice_currency = (invoice["currency"] or "").strip()
    # Unsupported currencies are already reported by check_invoice_data().
    # Only report the ERP mismatch here for otherwise-supported ISO codes;
    # this avoids two critical rows for the same invalid currency value.
    if (
        invoice_currency in ACCEPTED_CURRENCIES
        and invoice_currency not in po_currencies
    ):
        found.append(
            discrepancy(
                "currency",
                invoice_currency,
                ", ".join(sorted(po_currencies)),
                severity="critical",
            )
        )

    for line in lines:
        number = line["line_number"]

        po_line = match_po_line(line, po["line_items"])

        if po_line is None:
            found.append(
                discrepancy(
                    "item_code", line["item_code"] or line["description"], line=number
                )
            )

            continue

        if line["item_code"] and erp_get(f"/sku/{line['item_code']}") is None:
            found.append(
                discrepancy(
                    "item_code", line["item_code"], "not in SKU master", line=number
                )
            )

        for field, erp_key, tolerance in (
            ("quantity", "qty", QUANTITY_TOLERANCE),
            ("unit_price", "unit_price", PRICE_TOLERANCE),
        ):
            actual, expected = line[field], Decimal(po_line[erp_key])

            if actual is None:
                continue  # already reported as a missing field

            deviation = deviation_pct(actual, expected)

            if deviation is None or abs(deviation) > tolerance:
                found.append(
                    discrepancy(field, actual, expected, deviation, line=number)
                )

    return found, po["vendor_id"]
