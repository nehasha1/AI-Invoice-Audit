#----------------------
#!/usr/bin/env bash
# Phase 10: the six verification checks from the spec (reference.txt section 9). DESTRUCTIVE: test VM only.
# Usage: ./test-scripts/verify_phase10.sh
# Leaves the stack running with SCAN_EXISTING_ON_START=false (Check 4). Re-run Check 1 or `docker compose down -v`
# then `docker compose up -d` (default flag) to process the invoices again.
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
 
SERVICES="postgres qdrant redis mock-erp agent streamlit-ui"
rows()   { pg "SELECT count(*) FROM audit.invoice_audit"; }
points() { curl -s http://localhost:6333/collections/invoices | grep -o '"points_count":[0-9]*' | grep -o '[0-9]*'; }
ask()    { curl -s -X POST -H 'Content-Type: application/json' -d '{"question":"Why was invoice INV-1001 flagged?"}' http://localhost:8000/ask; }
wait_for_invoices() {
  for _ in $(seq 1 90); do
    [ "$(pg "SELECT count(*) FROM audit.invoice_audit WHERE processing_status='processing'")" = "0" ] && [ "$(rows)" -ge "$expected" ] && return
    sleep 5
  done
}
 
require_inputs
expected=$(find data/incoming -maxdepth 1 -type f \( -iname '*.pdf' -o -iname '*.docx' -o -iname '*.png' \) | wc -l | tr -d ' ')
 
echo "== Check 1: single-command startup from a clean state"
docker compose down -v >/dev/null 2>&1
docker compose up --build -d --wait
docker compose ps
healthy=$(docker compose ps --format '{{.Health}}' | grep -c healthy)
expect_eq "all six services report healthy" "6" "$healthy"
 
echo "== Check 2: end-to-end processing"
wait_for_invoices
expect_eq "invoices in the audit trail" "$expected" "$(rows)"
expect_eq "completed invoices with a stored report" "$(pg "SELECT count(*) FROM audit.invoice_audit WHERE processing_status='completed'")" "$(pg "SELECT count(*) FROM audit.invoice_audit WHERE report_json IS NOT NULL")"
[ "$(points)" -gt 0 ] && ok "Qdrant holds $(points) points" || bad "Qdrant is empty"
 
echo "== Check 3: persistence across restart (down keeps volumes)"
rows_before=$(rows); points_before=$(points)
docker compose down
docker compose up -d --wait
sleep 20
expect_eq "audit rows after restart" "$rows_before" "$(rows)"
expect_eq "Qdrant points after restart" "$points_before" "$(points)"
reply=$(ask); info "$reply"
echo "$reply" | grep -q '"route":"rag"' && echo "$reply" | grep -q 'INV-1001' && ok "RAG still answers about the indexed invoice" || bad "RAG answer missing" "$reply"
expect_eq "nothing was re-extracted after the restart" "0" "$(docker compose logs agent 2>&1 | grep -c ' extracted ')"
 
echo "== Check 4: deliberate data loss (down -v deletes the volumes)"
docker compose down -v
SCAN_EXISTING_ON_START=false docker compose up -d --wait
sleep 15
expect_eq "audit trail is empty" "0" "$(rows)"
index=$(curl -s -o /dev/null -w '%{http_code}' http://localhost:6333/collections/invoices)
expect_eq "RAG index is gone (collection not found)" "404" "$index"
info "Explanation: 'down -v' removes the named volumes pgdata and qdrantdata. SCAN_EXISTING_ON_START=false stops the agent re-ingesting the PDFs that are still in data/incoming."
 
echo "== Check 5: no secrets in images"
no_secrets_in_history invoice-agent:1.0 invoice-mock-erp:1.0 invoice-ui:1.0
 
echo "== Check 6: service-name resolution inside the agent container"
for host in postgres qdrant mock-erp; do
  expect_ok "agent resolves '$host'" docker compose exec -T agent getent hosts "$host"
done
 
summary
#-------------------------