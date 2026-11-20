"""Parser: turns the English invoice text into typed fields and line items (Nova Lite, JSON output)."""

import re
from datetime import date
from decimal import Decimal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .llm import ask_llm, load_prompt, parse_json_reply
from .settings import settings

with open(settings.config_dir / "rules.yaml", encoding="utf-8") as fh:
    SYMBOLS: dict = yaml.safe_load(fh).get("currency_symbol_map", {})


PO_PATTERN = re.compile(r"\bPO[-\s]?\d+\b", re.IGNORECASE)


def clean_number(value):
    """Accept 1234.5, '1,234.50' or '$12.00'; anything that is not a number becomes None."""

    if isinstance(value, str):
        value = re.sub(r"[^\d.\-]", "", value) or None

    return value


class ParsedLine(BaseModel):
    model_config = ConfigDict(coerce_numbers_to_str=True)

    item_code: str | None = None

    description: str | None = None

    quantity: Decimal | None = None

    unit_price: Decimal | None = None

    line_total: Decimal | None = None

    _numbers = field_validator("quantity", "unit_price", "line_total", mode="before")(
        clean_number
    )


class ParsedInvoice(BaseModel):
    model_config = ConfigDict(coerce_numbers_to_str=True)

    invoice_number: str | None = None

    invoice_date: date | None = None

    vendor_name: str | None = None

    po_number: str | None = None

    currency: str | None = None

    subtotal: Decimal | None = None

    tax_rate_percent: Decimal | None = None

    tax_amount: Decimal | None = None

    total_amount: Decimal | None = None

    line_items: list[ParsedLine] = Field(default_factory=list)

    _numbers = field_validator(
        "subtotal", "tax_rate_percent", "tax_amount", "total_amount", mode="before"
    )(clean_number)

    @field_validator("invoice_date", mode="before")
    @classmethod
    def lenient_date(cls, value):

        try:
            return date.fromisoformat(value) if isinstance(value, str) else value

        except ValueError:
            return (
                None  # an unreadable date is reported as a missing field, not a crash
            )

    @field_validator("currency", mode="before")
    @classmethod
    def to_iso_code(cls, value):

        value = SYMBOLS.get(value, value)

        if not isinstance(value, str) or not re.fullmatch(
            r"[A-Z]{3}", value.strip().upper()
        ):
            return None

        return value.strip().upper()


def parse_invoice(translated_text: str, email_subject: str | None) -> ParsedInvoice:

    prompt = load_prompt("parse")

    symbols = ", ".join(f"{symbol} = {code}" for symbol, code in SYMBOLS.items())

    user = (
        prompt["user"]
        .replace("{currency_symbols}", symbols)
        .replace("{text}", translated_text)
    )

    parsed = ParsedInvoice.model_validate(
        parse_json_reply(ask_llm(settings.model_reasoning, prompt["system"], user))
    )

    if not parsed.po_number:  # the PO is sometimes only in the email subject
        found = PO_PATTERN.search(email_subject or "")

        parsed.po_number = found.group(0).upper().replace(" ", "-") if found else None

    return parsed
