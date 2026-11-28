#!/usr/bin/env bash
# Phase 7: recommendation, JSON + HTML report in PostgreSQL, corrections and re-validation.
# Usage: ./test-scripts/verify_phase7.sh
# It EMPTIES the audit tables and restarts the agent so every invoice is processed again with the current code.
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
 
require_inputs
up_and_wait postgres qdrant redis mock-erp agent
expected=$(find data/incoming -maxdepth 1 -type f \( -iname '*.pdf' -o -iname '*.docx' -o -iname '*.png' \) | wc -l | tr -d ' ')
 
echo "== 1. Reprocess everything"
pg "DELETE FROM audit.discrepancies; DELETE FROM audit.invoice_line_items; DELETE FROM audit.human_feedback; DELETE FROM audit.invoice_audit" >/dev/null
docker compose restart agent >/dev/null
until [ "$(docker inspect --format '{{.State.Health.Status}}' "$(docker compose ps -q agent)")" = "healthy" ]; do sleep 3; done
for _ in $(seq 1 90); do
  finished=$(pg "SELECT count(*) FROM audit.invoice_audit WHERE processing_status<>'processing'")
  [ "${finished:-0}" -ge "$expected" ] && break
  sleep 5
done
expect_eq "all $expected invoices finished" "$expected" "$(pg "SELECT count(*) FROM audit.invoice_audit WHERE processing_status<>'processing'")"
info "failed rows:"; pg "SELECT regexp_replace(file_path,'.*/','')||' -> '||error_message FROM audit.invoice_audit WHERE processing_status='failed'"
 
echo "== 2. Recommendations"
pg "SELECT regexp_replace(file_path,'.*/','') f, validation_status v, recommendation r, translation_confidence c, (SELECT count(*) FROM audit.discrepancies d WHERE d.invoice_id=i.invoice_id) disc FROM audit.invoice_audit i ORDER BY 1" | column -s'|' -t
rec() { pg "SELECT recommendation FROM audit.invoice_audit WHERE file_path LIKE '%$1%'"; }
expect_eq "INV_ES_003 (clean)"           "approve" "$(rec INV_ES_003)"
expect_eq "INV_DE_004 (clean)"           "approve" "$(rec INV_DE_004)"
expect_eq "INV_EN_001 (price mismatch)"  "review"  "$(rec INV_EN_001)"
expect_eq "INV_EN_002 (no item code)"    "review"  "$(rec INV_EN_002)"
expect_eq "INV_EN_005 (scan, missing)"   "review"  "$(rec INV_EN_005)"
expect_eq "INV_EN_006 (missing fields)"  "review"  "$(rec INV_EN_006)"
info "Actual_invoice recommendation (VND is not an accepted currency, so reject is expected): $(rec Actual_invoice)"
 
echo "== 3. Reports are stored in PostgreSQL"
expect_eq "completed invoices without a JSON or HTML report" "0" "$(pg "SELECT count(*) FROM audit.invoice_audit WHERE processing_status='completed' AND (report_json IS NULL OR report_html IS NULL)")"
expect_eq "report has recommendation and summary" "approve|t" "$(pg "SELECT report_json->>'recommendation'||'|'||CASE WHEN length(report_json->>'summary')>0 THEN 't' ELSE 'f' END FROM audit.invoice_audit WHERE file_path LIKE '%INV_ES_003%'")"
expect_eq "report lists the discrepancy summary" "1" "$(pg "SELECT (report_json->'discrepancy_summary'->>'warning')::int FROM audit.invoice_audit WHERE file_path LIKE '%INV_EN_001%'")"
expect_eq "HTML report contains a table" "t" "$(pg "SELECT report_html LIKE '%<table%' FROM audit.invoice_audit WHERE file_path LIKE '%INV_EN_001%'")"
info "summary of INV_EN_001: $(pg "SELECT report_json->>'summary' FROM audit.invoice_audit WHERE file_path LIKE '%INV_EN_001%'")"
 
echo "== 4. Correction + re-validation (INV_EN_006 is missing its invoice number and currency)"
id=$(pg "SELECT invoice_id FROM audit.invoice_audit WHERE file_path LIKE '%INV_EN_006%'")
post() { curl -s -o /tmp/verify_reply -w '%{http_code}' -X POST -H 'Content-Type: application/json' -d "$2" "http://localhost:8000$1"; }
body='{"corrections":[{"field_name":"invoice_number","corrected_value":"INV-1006","corrected_by":"verify"},{"field_name":"currency","corrected_value":"INR","corrected_by":"verify"}]}'
expect_eq "POST /revalidate returns 200" "200" "$(post "/invoices/$id/revalidate" "$body")"
info "reply: $(cat /tmp/verify_reply)"
expect_eq "recommendation is now approve" "approve" "$(rec INV_EN_006)"
expect_eq "no discrepancies left" "0" "$(pg "SELECT count(*) FROM audit.discrepancies WHERE invoice_id='$id'")"
expect_eq "original invoice_number is untouched (still NULL)" "" "$(pg "SELECT coalesce(invoice_number,'') FROM audit.invoice_audit WHERE invoice_id='$id'")"
expect_eq "corrections are rows in human_feedback (original, corrected, revalidated)" "invoice_number||INV-1006|t,currency||INR|t" \
  "$(pg "SELECT string_agg(field_name||'|'||coalesce(original_value,'')||'|'||corrected_value||'|'||CASE WHEN revalidated THEN 't' ELSE 'f' END, ',' ORDER BY id) FROM audit.human_feedback WHERE invoice_id='$id'")"
expect_eq "the new report reflects the correction" "INV-1006" "$(pg "SELECT report_json->'invoice'->>'invoice_number' FROM audit.invoice_audit WHERE invoice_id='$id'")"
 
echo "== 5. Bad input is rejected"
expect_eq "unknown field -> 400" "400" "$(post "/invoices/$id/revalidate" '{"corrections":[{"field_name":"foo","corrected_value":"x","corrected_by":"v"}]}')"
expect_eq "invalid date -> 400" "400" "$(post "/invoices/$id/revalidate" '{"corrections":[{"field_name":"invoice_date","corrected_value":"31/12/2025","corrected_by":"v"}]}')"
expect_eq "unknown invoice -> 404" "404" "$(post "/invoices/00000000-0000-0000-0000-000000000000/revalidate" '{}')"
expect_eq "rejected input wrote nothing to human_feedback" "2" "$(pg "SELECT count(*) FROM audit.human_feedback WHERE invoice_id='$id'")"
 
summary
 
#-----------------------------
