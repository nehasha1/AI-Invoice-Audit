CREATE TABLE audit.invoice_audit (

  invoice_id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),

  file_path              VARCHAR(512) NOT NULL,            -- reference to the file, not the file

  file_checksum          VARCHAR(64)  NOT NULL UNIQUE,     -- detects reprocessing

  processing_status      VARCHAR(16)  NOT NULL DEFAULT 'processing',  -- processing | completed | failed

  error_message          TEXT,                             -- why a file failed

  extraction_method      VARCHAR(32),                      -- pdfplumber | docx | tesseract

  raw_extracted_text     TEXT,

  translated_text        TEXT,

  source_language        VARCHAR(8),

  translation_confidence NUMERIC(4,3),

  invoice_number         VARCHAR(64),

  vendor_name            VARCHAR(255),

  po_number              VARCHAR(64),

  invoice_date           DATE,

  currency               CHAR(3),

  tax_amount             NUMERIC(14,2),

  total_amount           NUMERIC(14,2),

  validation_status      VARCHAR(32),                      -- passed | failed | partial

  recommendation         VARCHAR(32),                      -- approve | review | reject

  report_json            JSONB,                            -- the report: the database is the system of record

  report_html            TEXT,

  extracted_raw          JSONB,                            -- leftovers: email sidecar, tax rate, vendor id ...

  thread_id              VARCHAR(128),                     -- LangGraph thread

  processed_at           TIMESTAMPTZ DEFAULT now()

);


 

CREATE TABLE audit.invoice_line_items (

  id          BIGSERIAL PRIMARY KEY,

  invoice_id  UUID REFERENCES audit.invoice_audit (invoice_id),

  line_number INTEGER,

  item_code   VARCHAR(64),

  description TEXT,

  quantity    NUMERIC(12,3),

  unit_price  NUMERIC(14,4),

  line_total  NUMERIC(14,2)

);


 

CREATE TABLE audit.discrepancies (

  id            BIGSERIAL PRIMARY KEY,

  invoice_id    UUID REFERENCES audit.invoice_audit (invoice_id),

  field_name    VARCHAR(64),

  line_number   INTEGER,

  invoice_value TEXT,

  erp_value     TEXT,

  deviation_pct NUMERIC(8,4),

  severity      VARCHAR(16),                               -- warning | critical

  detected_at   TIMESTAMPTZ DEFAULT now()

);


 

CREATE TABLE audit.human_feedback (

  id              BIGSERIAL PRIMARY KEY,

  invoice_id      UUID REFERENCES audit.invoice_audit (invoice_id),

  field_name      VARCHAR(64),

  line_number     INTEGER,                                 -- NULL for header fields

  original_value  TEXT,

  corrected_value TEXT,

  corrected_by    VARCHAR(128),

  corrected_at    TIMESTAMPTZ DEFAULT now(),

  revalidated     BOOLEAN DEFAULT FALSE

);


 

CREATE INDEX ON audit.invoice_line_items (invoice_id);

CREATE INDEX ON audit.discrepancies (invoice_id);

CREATE INDEX ON audit.human_feedback (invoice_id, field_name, corrected_at DESC);
