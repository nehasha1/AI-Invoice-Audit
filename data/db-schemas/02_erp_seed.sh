set -eo pipefail
 
: "${POSTGRES_USER:?POSTGRES_USER is not set}"
: "${POSTGRES_DB:?POSTGRES_DB is not set}"
 
SEED_DIR=/seed
VENDORS_FILE="$SEED_DIR/vendors.json"
SKUS_FILE="$SEED_DIR/sku_master.json"
POS_FILE="$SEED_DIR/PO Records.json"
 
for f in "$VENDORS_FILE" "$SKUS_FILE" "$POS_FILE"; do
  if [ ! -r "$f" ]; then
    echo "[init] ERROR: seed file not readable: $f (is ./ERP_mockdata mounted at /seed?)" >&2
    exit 1
  fi
done
 
read_json() { sed '1s/^\xEF\xBB\xBF//' "$1"; }
VENDORS_JSON="$(read_json "$VENDORS_FILE")"
SKUS_JSON="$(read_json "$SKUS_FILE")"
POS_JSON="$(read_json "$POS_FILE")"
 
echo "[init] seeding erp schema from $SEED_DIR"
 
PGCLIENTENCODING=UTF8 psql -v ON_ERROR_STOP=1 --no-psqlrc --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" -v vendors="$VENDORS_JSON" -v skus="$SKUS_JSON" -v pos="$POS_JSON" <<'EOSQL'
BEGIN;
 
INSERT INTO erp.vendors (vendor_id, vendor_name, country, currency)
SELECT v.vendor_id, v.vendor_name, v.country, v.currency
FROM jsonb_to_recordset(:'vendors'::jsonb)
     AS v(vendor_id text, vendor_name text, country text, currency text);
 
INSERT INTO erp.sku_master (item_code, category, uom, gst_rate)
SELECT s.item_code, s.category, s.uom, s.gst_rate
FROM jsonb_to_recordset(:'skus'::jsonb)
     AS s(item_code text, category text, uom text, gst_rate numeric);
 
INSERT INTO erp.purchase_orders (po_number, vendor_id)
SELECT p.po_number, p.vendor_id
FROM jsonb_to_recordset(:'pos'::jsonb) AS p(po_number text, vendor_id text);
 
INSERT INTO erp.po_line_items (po_number, line_number, item_code, description, qty, unit_price, currency)
SELECT po ->> 'po_number',
       li.ord::int,
       li.item ->> 'item_code',
       li.item ->> 'description',
       (li.item ->> 'qty')::numeric,
       (li.item ->> 'unit_price')::numeric,
       li.item ->> 'currency'
FROM jsonb_array_elements(:'pos'::jsonb) AS po,
     jsonb_array_elements(po -> 'line_items') WITH ORDINALITY AS li(item, ord);
 
COMMIT;
 
SELECT 'erp seed counts: vendors=' || (SELECT count(*) FROM erp.vendors)
    || ' pos=' || (SELECT count(*) FROM erp.purchase_orders)
    || ' po_lines=' || (SELECT count(*) FROM erp.po_line_items)
    || ' skus=' || (SELECT count(*) FROM erp.sku_master) AS seed_summary;
EOSQL
