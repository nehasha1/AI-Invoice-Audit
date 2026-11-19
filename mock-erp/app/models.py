from decimal import Decimal
from pydantic import BaseModel


class POLineItem(BaseModel):
    item_code: str
    description: str | None = None
    qty: Decimal
    unit_price: Decimal
    currency: str


class PurchaseOrder(BaseModel):
    po_number: str
    vendor_id: str
    line_items: list[POLineItem]


class Vendor(BaseModel):
    vendor_id: str
    vendor_name: str
    country: str | None = None
    currency: str


class Sku(BaseModel):
    item_code: str
    category: str | None = None
    uom: str | None = None
    gst_rate: Decimal | None = None


class Health(BaseModel):
    status: str
    db: str
