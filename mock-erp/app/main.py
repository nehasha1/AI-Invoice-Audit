import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from psycopg_pool import ConnectionPool

from . import db
from .models import Health, POLineItem, PurchaseOrder, Sku, Vendor

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("mock_erp")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    try:
        app.state.pool = db.open_pool()
    except Exception:
        log.critical(
            "Startup failed: database unavailable or misconfigured",
            exc_info=True,
        )
        raise

    yield
    app.state.pool.close()


app = FastAPI(title="Mock ERP", version="1.0", lifespan=lifespan)


def get_pool(request: Request) -> ConnectionPool:
    return request.app.state.pool


PoolDep = Annotated[ConnectionPool, Depends(get_pool)]


def _key(value: str) -> str:
    # Identifiers in the ERP are uppercase; tolerate stray whitespace or case.
    return value.strip().upper()


@app.get("/health", response_model=Health)
def health(pool: PoolDep) -> Health | JSONResponse:
    try:
        with pool.connection(timeout=3) as conn:
            conn.execute("SELECT 1")
    except Exception:
        log.exception("Health check failed")
        return JSONResponse(
            status_code=503,
            content={"status": "unavailable", "db": "down"},
        )

    return Health(status="ok", db="up")


@app.get("/po/{po_number}", response_model=PurchaseOrder)
def get_po(po_number: str, pool: PoolDep) -> PurchaseOrder:
    key = _key(po_number)
    with pool.connection() as conn:
        header = conn.execute(
            """
            SELECT po_number, vendor_id
            FROM erp.purchase_orders
            WHERE po_number = %s
            """,
            (key,),
        ).fetchone()
        if header is None:
            raise HTTPException(status_code=404, detail="PO not found")

        lines = conn.execute(
            """
            SELECT item_code, description, qty, unit_price, currency
            FROM erp.po_line_items
            WHERE po_number = %s
            ORDER BY line_number
            """,
            (key,),
        ).fetchall()

    return PurchaseOrder(
        po_number=header["po_number"],
        vendor_id=header["vendor_id"],
        line_items=[POLineItem(**row) for row in lines],
    )


@app.get("/vendor/{vendor_id}", response_model=Vendor)
def get_vendor(vendor_id: str, pool: PoolDep) -> Vendor:
    with pool.connection() as conn:
        row = conn.execute(
            """
            SELECT vendor_id, vendor_name, country, currency
            FROM erp.vendors
            WHERE vendor_id = %s
            """,
            (_key(vendor_id),),
        ).fetchone()

    if row is None:
        raise HTTPException(status_code=404, detail="Vendor not found")

    return Vendor(**row)


@app.get("/sku/{sku_code}", response_model=Sku)
def get_sku(sku_code: str, pool: PoolDep) -> Sku:
    with pool.connection() as conn:
        row = conn.execute(
            """
            SELECT item_code, category, uom, gst_rate
            FROM erp.sku_master
            WHERE item_code = %s
            """,
            (_key(sku_code),),
        ).fetchone()

    if row is None:
        raise HTTPException(status_code=404, detail="SKU not found")

    return Sku(**row)
