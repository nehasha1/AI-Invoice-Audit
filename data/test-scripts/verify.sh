#!/usr/bin/env bash
# Verification for the stack (temporary: removed in the final cleanup).
# Usage: ./test-scripts/verify.sh
# WARNING: starts with `docker compose down -v` (deletes the postgres/qdrant volumes) so every run begins clean.
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
q() { pg_admin "$1" 2>/dev/null; }
stop_if_failed() { if [ "$FAIL" -gt 0 ]; then echo "Stopping: fix the failures above first."; summary; exit 1; fi; }
 
echo "== 0. Inputs exist on the host (a missing bind-mount source makes Docker create an EMPTY directory)"
for f in "data/ERP_mockdata/vendors.json" "data/ERP_mockdata/sku_master.json" "data/ERP_mockdata/PO Records.json" "config/rules.yaml"; do
  [ -s "$f" ] && ok "found $f" || bad "missing or empty: $f"
done
expected=$(find data/incoming -maxdepth 1 -type f \( -iname '*.pdf' -o -iname '*.docx' -o -iname '*.png' \) 2>/dev/null | wc -l | tr -d ' ')
[ "$expected" -gt 0 ] && ok "data/incoming has $expected invoice files" || bad "no invoice files in data/incoming"
stop_if_failed
 
echo "== 1. Clean start"
docker compose down -v >/dev/null 2>&1
up_and_wait postgres qdrant redis mock-erp agent
docker compose ps
 
echo "== 2. Database"
expect_eq "schemas" "audit,erp,langgraph" "$(q "SELECT string_agg(schema_name, ',' ORDER BY schema_name) FROM information_schema.schemata WHERE schema_name IN ('audit','erp','langgraph')")"
expect_eq "audit tables" "discrepancies,human_feedback,invoice_audit,invoice_line_items" "$(q "SELECT string_agg(table_name, ',' ORDER BY table_name) FROM information_schema.tables WHERE table_schema='audit'")"
expect_eq "ERP seed vendors,pos,lines,skus" "6,6,11,11" "$(q "SELECT (SELECT count(*) FROM erp.vendors)||','||(SELECT count(*) FROM erp.purchase_orders)||','||(SELECT count(*) FROM erp.po_line_items)||','||(SELECT count(*) FROM erp.sku_master)")"
expect_eq "UTF-8 intact" "Transporte Ibérico S.A." "$(q "SELECT vendor_name FROM erp.vendors WHERE vendor_id='VEND-003'")"
n=$(q "SELECT count(*) FROM information_schema.tables WHERE table_schema='langgraph'")
[ "${n:-0}" -ge 4 ] && ok "LangGraph checkpoint tables in schema langgraph ($n)" || bad "langgraph tables: ${n:-0}"
stop_if_failed
 
echo "== 3. mock-erp"
expect_ok "GET /health" bash -c "curl -fsS localhost:8001/health | grep -q ok"
expect_ok "GET /po/PO-1003 returns VEND-003" bash -c "curl -fsS localhost:8001/po/PO-1003 | grep -q VEND-003"
expect_eq "unknown PO -> 404" "404" "$(curl -s -o /dev/null -w '%{http_code}' localhost:8001/po/NOPE)"
expect_ok "GET /vendor/VEND-001" curl -fsS localhost:8001/vendor/VEND-001
expect_ok "GET /sku/SKU-001" curl -fsS localhost:8001/sku/SKU-001
 
echo "== 4. agent and images"
expect_ok "GET /health, all dependencies ok" bash -c "curl -fsS localhost:8000/health | grep -q '\"status\":\"ok\"'"
expect_eq "agent runs as non-root" "10001" "$(docker compose exec -T agent id -u | tr -d '\r')"
langs=$(docker compose exec -T agent tesseract --list-langs 2>&1)
for l in eng spa deu; do printf '%s' "$langs" | grep -qx "$l" && ok "tesseract $l" || bad "tesseract $l missing"; done
for h in postgres qdrant redis mock-erp; do expect_ok "agent resolves $h by name" docker compose exec -T agent python -c "import socket; socket.gethostbyname('$h')"; done
if docker compose exec -T agent sh -c 'touch /data/incoming/.probe' >/dev/null 2>&1; then bad "incoming/ is writable"; else ok "incoming/ is read-only"; fi
size=$(docker image inspect --format '{{.Size}}' invoice-agent:1.0)
info "agent image: $((size / 1000000)) MB"; [ "$size" -lt 1500000000 ] && ok "agent image under 1.5 GB" || bad "agent image too large"
hist=$(docker history --no-trunc invoice-agent:1.0 invoice-mock-erp:1.0 2>&1); leak=""
for v in POSTGRES_PASSWORD AWS_SECRET_ACCESS_KEY AWS_ACCESS_KEY_ID; do
  val="${!v:-}"; if [ -n "$val" ] && printf '%s' "$hist" | grep -qF -- "$val"; then leak="$leak $v"; fi
done
[ -z "$leak" ] && ok "no secrets in image history" || bad "secrets in image history:$leak"
stop_if_failed
 
echo "== 5. Ingestion of data/incoming (the agent processes existing files on start; waits up to 6 min)"
for _ in $(seq 1 72); do
  done_rows=$(q "SELECT count(*) FROM audit.invoice_audit WHERE processing_status<>'processing'")
  [ "${done_rows:-0}" -ge "$expected" ] && break
  sleep 5
done
q "SELECT regexp_replace(file_path,'.*/','') f, processing_status s, extraction_method m, source_language l, translation_confidence c, length(raw_extracted_text) raw, left(coalesce(error_message,''),70) err FROM audit.invoice_audit ORDER BY 1" | column -s'|' -t
expect_eq "one row per invoice file ($expected)" "$expected" "$(q "SELECT count(*) FROM audit.invoice_audit")"
expect_eq "no rows for sidecars or README" "0" "$(q "SELECT count(*) FROM audit.invoice_audit WHERE file_path ~* '(meta\\.json|readme\\.md)$'")"
expect_eq "completed rows have raw text, translation and language" "0" "$(q "SELECT count(*) FROM audit.invoice_audit WHERE processing_status='completed' AND (coalesce(raw_extracted_text,'')='' OR coalesce(translated_text,'')='' OR source_language IS NULL)")"
expect_eq "email sidecar stored in extracted_raw" "0" "$(q "SELECT count(*) FROM audit.invoice_audit WHERE extracted_raw->'email'->>'subject' IS NULL")"
info "failed rows (INV_EN_006_malformed.pdf may legitimately fail):"
q "SELECT regexp_replace(file_path,'.*/','')||' -> '||error_message FROM audit.invoice_audit WHERE processing_status='failed'"
 
echo "== 6. Renamed duplicate is skipped; restart reprocesses nothing"
src=$(find data/incoming -maxdepth 1 -type f -iname 'INV_EN_001*' ! -name '*.meta.json' | head -1)
before=$(q "SELECT count(*) FROM audit.invoice_audit")
cp "$src" data/incoming/zz_copy.pdf; sleep 10
expect_eq "renamed copy adds no row" "$before" "$(q "SELECT count(*) FROM audit.invoice_audit")"
docker compose logs --no-log-prefix agent 2>&1 | grep -q "skipped zz_copy.pdf" && ok "log shows the duplicate was skipped" || bad "no 'skipped zz_copy.pdf' log line"
rm -f data/incoming/zz_copy.pdf
docker compose restart agent >/dev/null; up_and_wait agent; sleep 10
expect_eq "row count unchanged after restart" "$before" "$(q "SELECT count(*) FROM audit.invoice_audit")"
 
summary
 