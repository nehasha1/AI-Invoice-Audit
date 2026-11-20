CREATE TABLE erp.vendors (                -- vendors.json

  vendor_id   VARCHAR(16)  PRIMARY KEY,

  vendor_name VARCHAR(255) NOT NULL,

  country     VARCHAR(64),                -- free text in the source data ("UK", "Spain", ...)

  currency    CHAR(3)      NOT NULL

);


 

CREATE TABLE erp.purchase_orders (        -- PO Records.json (header)

  po_number VARCHAR(64) PRIMARY KEY,

  vendor_id VARCHAR(16) NOT NULL REFERENCES erp.vendors (vendor_id)

);


 

CREATE TABLE erp.po_line_items (          -- PO Records.json (line_items[])

  id          BIGSERIAL     PRIMARY KEY,

  po_number   VARCHAR(64)   NOT NULL REFERENCES erp.purchase_orders (po_number),

  line_number INTEGER       NOT NULL,     -- position within the PO, starting at 1

  item_code   VARCHAR(64)   NOT NULL,

  description TEXT,                       -- Spanish/German for PO-1003 and PO-1004

  qty         NUMERIC(12,3) NOT NULL,

  unit_price  NUMERIC(14,4) NOT NULL,

  currency    CHAR(3)       NOT NULL,     -- per line: the source data has no PO-level currency

  UNIQUE (po_number, line_number)

);


 

CREATE TABLE erp.sku_master (             -- sku_master.json

  item_code VARCHAR(64) PRIMARY KEY,

  category  VARCHAR(64),

  uom       VARCHAR(16),

  gst_rate  NUMERIC(5,2)                  -- percent; the source has no price or description

);


 

CREATE INDEX ON erp.po_line_items (po_number);

