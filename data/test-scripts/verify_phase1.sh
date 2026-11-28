#!/usr/bin/env bash
# Phase 1: postgres + qdrant + redis, schemas, ERP seed, audit tables.
# Usage: ./test-scripts/verify_phase1.sh [--clean] [--persistence]
#   --clean        start with `docker compose down -v` (deletes volumes: use after changing db/ test-scripts)
#   --persistence  also proves `down` keeps data and `down -v` deletes it (DESTRUCTIVE, test VM only)
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
 
echo "== 1. Inputs and compose file"
require_inputs
expect_ok "docker compose config is valid" docker compose config -q
if [ "${1:-}" = "--clean" ] || [ "${2:-}" = "--clean" ]; then docker compose down -v >/dev/null 2>&1; info "volumes removed"; fi
 
echo "== 2. Start infrastructure and wait for healthy"
up_and_wait postgres qdrant redis
docker compose ps
 
echo "== 3. Schemas and ERP seed"
expect_eq "schemas audit, erp, langgraph" "audit,erp,langgraph" \
  "$(pg "SELECT string_agg(schema_name, ',' ORDER BY schema_name) FROM information_schema.schemata WHERE schema_name IN ('audit','erp','langgraph')")"
expect_eq "seed counts vendors,pos,po_lines,skus = 6,6,11,11" "6,6,11,11" \
  "$(pg "SELECT (SELECT count(*) FROM erp.vendors)||','||(SELECT count(*) FROM erp.purchase_orders)||','||(SELECT count(*) FROM erp.po_line_items)||','||(SELECT count(*) FROM erp.sku_master)")"
expect_eq "UTF-8 intact: VEND-003 name" "Transporte Ibérico S.A." "$(pg "SELECT vendor_name FROM erp.vendors WHERE vendor_id='VEND-003'")"
expect_eq "PO-1003 line 1 description" "Cajas de carton" "$(pg "SELECT description FROM erp.po_line_items WHERE po_number='PO-1003' AND line_number=1")"
expect_eq "PO-1001 line 1 unit_price is exact" "12.0000" "$(pg "SELECT unit_price FROM erp.po_line_items WHERE po_number='PO-1001' AND line_number=1")"
expect_eq "PO-1006 is INR" "INR" "$(pg "SELECT DISTINCT trim(currency) FROM erp.po_line_items WHERE po_number='PO-1006'")"
expect_eq "SKU-001 gst_rate" "10.00" "$(pg "SELECT gst_rate FROM erp.sku_master WHERE item_code='SKU-001'")"
 
echo "== 4. Audit schema"
expect_eq "audit tables" "discrepancies,human_feedback,invoice_audit,invoice_line_items" \
  "$(pg "SELECT string_agg(table_name, ',' ORDER BY table_name) FROM information_schema.tables WHERE table_schema='audit'")"
expect_eq "money columns are NUMERIC" "numeric,numeric,numeric" \
  "$(pg "SELECT string_agg(data_type, ',' ORDER BY column_name) FROM information_schema.columns WHERE table_schema='audit' AND table_name='invoice_audit' AND column_name IN ('total_amount','tax_amount','translation_confidence')")"
expect_eq "invoice_date is DATE" "date" "$(pg "SELECT data_type FROM information_schema.columns WHERE table_schema='audit' AND table_name='invoice_audit' AND column_name='invoice_date'")"
expect_eq "file_checksum is UNIQUE" "1" "$(pg "SELECT count(*) FROM pg_indexes WHERE schemaname='audit' AND tablename='invoice_audit' AND indexdef ILIKE '%UNIQUE%file_checksum%'")"
expect_eq "line items are rows in their own table" "invoice_id" "$(pg "SELECT column_name FROM information_schema.columns WHERE table_schema='audit' AND table_name='invoice_line_items' AND column_name='invoice_id'")"
 
echo "== 5. Qdrant, Redis, volumes"
expect_ok "qdrant /readyz from host" curl -fsS http://localhost:6333/readyz
expect_eq "redis PING" "PONG" "$(docker compose exec -T redis redis-cli ping | tr -d '\r')"
expect_eq "named volumes pgdata + qdrantdata exist" "2" "$(docker volume ls --format '{{.Name}}' | grep -cE '_(pgdata|qdrantdata)$')"
expect_eq "redis persistence is off (disposable)" "|no" \
  "$(docker compose exec -T redis redis-cli config get save | tail -n1 | tr -d '\r')|$(docker compose exec -T redis redis-cli config get appendonly | tail -n1 | tr -d '\r')"
errs=$(docker compose logs postgres 2>&1 | grep -E "ERROR|FATAL" | head -5)
if [ -z "$errs" ]; then ok "no ERROR/FATAL lines in postgres logs"; else bad "postgres log contains errors" "$errs"; fi
 
if [ "${1:-}" = "--persistence" ] || [ "${2:-}" = "--persistence" ]; then
  echo "== 6. Persistence: down keeps data, down -v deletes it"
  pg "INSERT INTO audit.invoice_audit(file_path,file_checksum) VALUES ('marker', repeat('9',64))" >/dev/null
  docker compose down
  up_and_wait postgres qdrant redis
  expect_eq "audit row survives 'down' (volume kept)" "1" "$(pg "SELECT count(*) FROM audit.invoice_audit WHERE file_checksum=repeat('9',64)")"
  docker compose down -v
  up_and_wait postgres qdrant redis
  expect_eq "audit row gone after 'down -v'" "0" "$(pg "SELECT count(*) FROM audit.invoice_audit WHERE file_checksum=repeat('9',64)")"
  expect_eq "ERP re-seeded after 'down -v'" "6" "$(pg "SELECT count(*) FROM erp.vendors")"
fi
 
summary
