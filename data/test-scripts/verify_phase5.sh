#!/usr/bin/env bash
# Phase 5: ingestion of the provided invoices (extraction, translation, sidecars, duplicates, restart).
# Usage: ./test-scripts/verify_phase5.sh
# Prerequisite: data/incoming holds the invoices and SCAN_EXISTING_ON_START is true (default).
# It adds then removes two probe files in data/incoming and deletes the probe's audit row.
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
 
require_inputs
up_and_wait postgres qdrant redis mock-erp agent
if [ "${1:-}" = "--retry-failed" ]; then   # failed rows are never retried (checksum already recorded): clear them first
  pg "DELETE FROM audit.invoice_audit WHERE processing_status='failed'" >/dev/null
  docker compose restart agent >/dev/null
  until [ "$(docker inspect --format '{{.State.Health.Status}}' "$(docker compose ps -q agent)")" = "healthy" ]; do sleep 3; done
  info "cleared failed rows and restarted the agent"
fi
expected=$(find data/incoming -maxdepth 1 -type f \( -iname '*.pdf' -o -iname '*.docx' -o -iname '*.png' \) | wc -l | tr -d ' ')
info "invoice files in data/incoming: $expected"
 
echo "== 1. Wait for processing (up to 6 min)"
for _ in $(seq 1 72); do
  finished=$(pg "SELECT count(*) FROM audit.invoice_audit WHERE processing_status<>'processing'")
  [ "${finished:-0}" -ge "$expected" ] && break
  sleep 5
done
pg "SELECT regexp_replace(file_path,'.*/','') f, processing_status s, extraction_method m, source_language l, translation_confidence c, length(raw_extracted_text) raw, left(coalesce(error_message,''),70) err FROM audit.invoice_audit ORDER BY 1" | column -s'|' -t
 
echo "== 2. Rows"
expect_eq "one row per invoice file" "$expected" "$(pg "SELECT count(*) FROM audit.invoice_audit")"
expect_eq "no row for *.meta.json or README.md" "0" "$(pg "SELECT count(*) FROM audit.invoice_audit WHERE file_path ~* '(meta\\.json|readme\\.md)$'")"
expect_eq "nothing left in 'processing'" "0" "$(pg "SELECT count(*) FROM audit.invoice_audit WHERE processing_status='processing'")"
expect_eq "every row has a 64-char checksum and a thread_id" "0" "$(pg "SELECT count(*) FROM audit.invoice_audit WHERE length(file_checksum)<>64 OR thread_id IS NULL")"
expect_eq "rows without a stored email sidecar = invoices without a .meta.json" "$(( expected - $(ls data/incoming/*.meta.json | wc -l) ))" "$(pg "SELECT count(*) FROM audit.invoice_audit WHERE extracted_raw->'email'->>'subject' IS NULL")"
echo "== 3. Completed rows have text"
expect_eq "completed rows missing raw text" "0" "$(pg "SELECT count(*) FROM audit.invoice_audit WHERE processing_status='completed' AND coalesce(raw_extracted_text,'')=''")"
expect_eq "completed rows missing translation, language or confidence" "0" "$(pg "SELECT count(*) FROM audit.invoice_audit WHERE processing_status='completed' AND (coalesce(translated_text,'')='' OR source_language IS NULL OR translation_confidence IS NULL)")"
info "failed rows (INV_EN_006_malformed.pdf may legitimately fail):"
pg "SELECT regexp_replace(file_path,'.*/','')||' -> '||error_message FROM audit.invoice_audit WHERE processing_status='failed'"
 
echo "== 4. Per-file expectations"
expect_eq "PNG scan read with Tesseract" "tesseract" "$(pg "SELECT extraction_method FROM audit.invoice_audit WHERE file_path ILIKE '%scan%.png' LIMIT 1")"
expect_eq "digital PDF uses the text layer (no OCR)" "pdfplumber" "$(pg "SELECT extraction_method FROM audit.invoice_audit WHERE file_path ILIKE '%INV_EN_001%' LIMIT 1")"
expect_eq "Spanish invoice detected as es" "es" "$(pg "SELECT source_language FROM audit.invoice_audit WHERE file_path ILIKE '%INV_ES_%' AND processing_status='completed' LIMIT 1")"
expect_eq "German invoice detected as de" "de" "$(pg "SELECT source_language FROM audit.invoice_audit WHERE file_path ILIKE '%INV_DE_%' AND processing_status='completed' LIMIT 1")"
expect_eq "English invoice detected as en" "en" "$(pg "SELECT source_language FROM audit.invoice_audit WHERE file_path ILIKE '%INV_EN_001%' LIMIT 1")"
pg "SELECT regexp_replace(file_path,'.*/','')||': '||left(translated_text,140) FROM audit.invoice_audit WHERE source_language IN ('es','de') AND processing_status='completed'"
 
echo "== 5. Renamed duplicate is skipped"
src=$(find data/incoming -maxdepth 1 -type f -iname 'INV_EN_001*' ! -name '*.meta.json' | head -1)
before=$(pg "SELECT count(*) FROM audit.invoice_audit")
cp "$src" data/incoming/zz_copy.pdf; sleep 10
expect_eq "no new row for the renamed copy" "$before" "$(pg "SELECT count(*) FROM audit.invoice_audit")"
docker compose logs --no-log-prefix agent 2>&1 | grep -q "skipped zz_copy.pdf" && ok "log shows the copy was skipped" || bad "no 'skipped zz_copy.pdf' log line"
rm -f data/incoming/zz_copy.pdf
 
echo "== 6. Unsupported file is recorded as failed"
echo "not an invoice" > data/incoming/zz_probe.txt; sleep 10
expect_eq "zz_probe.txt row" "failed|unsupported file type: .txt" "$(pg "SELECT processing_status||'|'||error_message FROM audit.invoice_audit WHERE file_path LIKE '%zz_probe.txt'")"
rm -f data/incoming/zz_probe.txt
pg "DELETE FROM audit.invoice_audit WHERE file_path LIKE '%zz_probe.txt'" >/dev/null
 
echo "== 7. Restart: nothing is reprocessed (OCR / LLM not repeated)"
rows=$(pg "SELECT count(*) FROM audit.invoice_audit")
mark=$(date -u +%Y-%m-%dT%H:%M:%SZ)
docker compose restart agent >/dev/null
until [ "$(docker inspect --format '{{.State.Health.Status}}' "$(docker compose ps -q agent)")" = "healthy" ]; do sleep 3; done
sleep 10
expect_eq "row count unchanged after restart" "$rows" "$(pg "SELECT count(*) FROM audit.invoice_audit")"
new_logs=$(docker compose logs --no-log-prefix --since "$mark" agent 2>&1)
skipped=$(printf '%s' "$new_logs" | grep -c "already in the audit trail")
[ "$skipped" -ge "$expected" ] && ok "startup scan skipped $skipped already-audited files" || bad "expected >= $expected 'already in the audit trail' lines, got $skipped"
expect_eq "no extraction after restart" "0" "$(printf '%s' "$new_logs" | grep -c ' extracted ')"
 
summary
