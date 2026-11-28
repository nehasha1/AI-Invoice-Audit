#!/usr/bin/env bash
# Phase 6: parsing and validation of the provided invoices against the expectations below.
# Usage: ./test-scripts/verify_phase6.sh
# It EMPTIES the audit tables and restarts the agent, so every invoice is processed again with the new code
# (translations come from the Redis cache when available).
#
# Expected outcomes, derived by hand from the invoice texts and the ERP data:
#   INV_EN_001  PO-1001  unit price of SKU-002 is 3.50, ERP says 3.00            -> unit_price on line 2
#   INV_EN_002  PO-1002  no item code on the invoice                              -> item_code missing, line 1
#   INV_ES_003  PO-1003  everything matches                                       -> no discrepancies
#   INV_DE_004  PO-1004  everything matches                                       -> no discrepancies
#   INV_EN_005  PO-1005  scanned: no currency, no item codes                      -> currency, item_code lines 1 and 2
#   INV_EN_006  PO-1006  no invoice number, no currency                           -> currency, invoice_number
#   Actual_invoice       no PO number anywhere                                    -> po_number
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

require_inputs
up_and_wait postgres qdrant redis mock-erp agent
expected=$(find data/incoming -maxdepth 1 -type f \( -iname '*.pdf' -o -iname '*.docx' -o -iname '*.png' \) | wc -l | tr -d ' ')
 
echo "== 1. Reprocess everything with the current code"
pg "DELETE FROM audit.discrepancies; DELETE FROM audit.invoice_line_items; DELETE FROM audit.human_feedback; DELETE FROM audit.invoice_audit" >/dev/null
docker compose restart agent >/dev/null
until [ "$(docker inspect --format '{{.State.Health.Status}}' "$(docker compose ps -q agent)")" = "healthy" ]; do sleep 3; done
for _ in $(seq 1 72); do
  finished=$(pg "SELECT count(*) FROM audit.invoice_audit WHERE processing_status<>'processing'")
  [ "${finished:-0}" -ge "$expected" ] && break
  sleep 5
done
expect_eq "all $expected invoices finished" "$expected" "$(pg "SELECT count(*) FROM audit.invoice_audit WHERE processing_status<>'processing'")"
info "failed rows:"; pg "SELECT regexp_replace(file_path,'.*/','')||' -> '||error_message FROM audit.invoice_audit WHERE processing_status='failed'"
 
echo "== 2. Parsed fields"
pg "SELECT regexp_replace(file_path,'.*/','') f, invoice_number no, invoice_date d, left(vendor_name,24) vendor, po_number po, currency cur, tax_amount tax, total_amount total, (SELECT count(*) FROM audit.invoice_line_items l WHERE l.invoice_id=i.invoice_id) lines FROM audit.invoice_audit i ORDER BY 1" | column -s'|' -t
 
field() { pg "SELECT coalesce($2::text,'') FROM audit.invoice_audit WHERE file_path LIKE '%$1%'"; }
lines() { pg "SELECT count(*) FROM audit.invoice_line_items l JOIN audit.invoice_audit i USING (invoice_id) WHERE i.file_path LIKE '%$1%'"; }
found() { pg "SELECT coalesce(string_agg(field_name||':'||coalesce(line_number::text,'-'), ',' ORDER BY field_name, line_number), '') FROM audit.discrepancies d JOIN audit.invoice_audit i USING (invoice_id) WHERE i.file_path LIKE '%$1%'"; }
 
check_invoice() { # file number date vendor po currency tax total lines
  expect_eq "$1 invoice_number" "$2" "$(field "$1" invoice_number)"
  expect_eq "$1 invoice_date"   "$3" "$(field "$1" invoice_date)"
  expect_eq "$1 vendor_name"    "$4" "$(field "$1" vendor_name)"
  expect_eq "$1 po_number"      "$5" "$(field "$1" po_number)"
  expect_eq "$1 currency"       "$6" "$(field "$1" "trim(currency)")"
  expect_eq "$1 tax_amount"     "$7" "$(field "$1" tax_amount)"
  expect_eq "$1 total_amount"   "$8" "$(field "$1" total_amount)"
  expect_eq "$1 line items"     "$9" "$(lines "$1")"
}
 
echo "== 3. Typed values (money is exact NUMERIC, dates are DATE)"
check_invoice INV_EN_001 "INV-1001"     2025-03-14 "Global Logistics Ltd" PO-1001 USD 147.00 1617.00 3
check_invoice INV_ES_003 "FAC-2025-003" 2025-04-10 "Transporte Ibérico S.A." PO-1003 EUR 34.00 374.00 2
check_invoice INV_DE_004 "RE-2025-004"  2025-05-02 "HafenLogistik GmbH" PO-1004 EUR 160.00 1760.00 2
check_invoice INV_EN_002 "INV-1002"     2025-04-20 "BlueOcean Transport Co." PO-1002 USD 25.00 275.00 1
expect_eq "INV_EN_005 total_amount" "255.75" "$(field INV_EN_005 total_amount)"
expect_eq "INV_EN_005 line items" "2" "$(lines INV_EN_005)"
expect_eq "INV_EN_006 po_number" "PO-1006" "$(field INV_EN_006 po_number)"
expect_eq "INV_EN_006 total_amount" "44000.00" "$(field INV_EN_006 total_amount)"
 
echo "== 4. Discrepancies (one row per mismatched field)"
expect_eq "INV_EN_001" "unit_price:2" "$(found INV_EN_001)"
expect_eq "INV_EN_002" "item_code:1" "$(found INV_EN_002)"
expect_eq "INV_ES_003" "" "$(found INV_ES_003)"
expect_eq "INV_DE_004" "" "$(found INV_DE_004)"
expect_eq "INV_EN_005" "currency:-,item_code:1,item_code:2" "$(found INV_EN_005)"
expect_eq "INV_EN_006" "currency:-,invoice_number:-" "$(found INV_EN_006)"
case "$(found Actual_invoice)" in *po_number:-*) ok "Actual_invoice: po_number flagged";; *) bad "Actual_invoice: expected po_number flagged" "$(found Actual_invoice)";; esac
 
echo "== 5. Deviation and both values are recorded"
expect_eq "INV_EN_001 unit_price: invoice | ERP | deviation | severity" "3.5000|3.0000|16.6667|warning" \
  "$(pg "SELECT invoice_value||'|'||erp_value||'|'||deviation_pct||'|'||severity FROM audit.discrepancies d JOIN audit.invoice_audit i USING (invoice_id) WHERE i.file_path LIKE '%INV_EN_001%' AND field_name='unit_price'")"
info "all discrepancies:"
pg "SELECT regexp_replace(file_path,'.*/','')||' | '||field_name||' line '||coalesce(line_number::text,'-')||' | invoice='||coalesce(invoice_value,'')||' erp='||coalesce(erp_value,'')||' dev='||coalesce(deviation_pct::text,'')||' '||severity FROM audit.discrepancies d JOIN audit.invoice_audit i USING (invoice_id) ORDER BY 1"
 
echo "== 6. The ERP is reached through its HTTP API"
expect_eq "vendor id resolved via ERP for INV_EN_001" "VEND-001" "$(pg "SELECT extracted_raw->>'vendor_id' FROM audit.invoice_audit WHERE file_path LIKE '%INV_EN_001%'")"
[ "$(docker compose logs mock-erp 2>&1 | grep -c 'GET /po/PO-1001')" -ge 1 ] && ok "mock-erp served GET /po/PO-1001" || bad "no GET /po/PO-1001 in mock-erp logs"
 
summary
 
#----------------------------------
