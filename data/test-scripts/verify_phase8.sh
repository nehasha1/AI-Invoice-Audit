#!/usr/bin/env bash
# Phase 8: Qdrant index, structured (SQL) and open-ended (RAG) answers, filters, scores, Redis cache.
# Usage: ./test-scripts/verify_phase8.sh    (run after verify_phase7.sh: it needs processed, indexed invoices)
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
 
up_and_wait postgres qdrant redis mock-erp agent
id() { pg "SELECT invoice_id FROM audit.invoice_audit WHERE file_path LIKE '%$1%'"; }
ask() { # question [invoice_id]  -> JSON reply in /tmp/verify_reply
  local body="{\"question\": \"$1\"$( [ -n "${2:-}" ] && echo ", \"invoice_id\": \"$2\"")}"
  curl -s -o /tmp/verify_reply -w '%{http_code}' -X POST -H 'Content-Type: application/json' -d "$body" http://localhost:8000/ask
}
 
echo "== 1. Qdrant collection"
col=$(curl -s http://localhost:6333/collections/invoices)
points=$(echo "$col" | grep -o '"points_count":[0-9]*' | grep -o '[0-9]*')
[ "${points:-0}" -gt 0 ] && ok "collection 'invoices' has $points points" || bad "collection 'invoices' missing or empty" "$col"
sample=$(curl -s -X POST http://localhost:6333/collections/invoices/points/scroll -H 'Content-Type: application/json' -d '{"limit":1,"with_payload":true}')
for key in invoice_id chunk_text source_type vendor language; do
  echo "$sample" | grep -q "\"$key\"" && ok "payload has $key" || bad "payload is missing $key" "$sample"
done
for kind in invoice report; do
  n=$(curl -s -X POST http://localhost:6333/collections/invoices/points/count -H 'Content-Type: application/json' \
      -d "{\"filter\":{\"must\":[{\"key\":\"source_type\",\"match\":{\"value\":\"$kind\"}}]},\"exact\":true}" | grep -o '"count":[0-9]*' | grep -o '[0-9]*')
  [ "${n:-0}" -gt 0 ] && ok "$n '$kind' chunks indexed" || bad "no '$kind' chunks in Qdrant"
done
 
echo "== 2. Structured questions are answered from PostgreSQL"
expect_eq "HTTP status" "200" "$(ask 'How many invoices were rejected?')"; info "$(cat /tmp/verify_reply)"
grep -q '"route":"sql"' /tmp/verify_reply && ok "route is sql" || bad "route is not sql" "$(cat /tmp/verify_reply)"
expect_eq "HTTP status" "200" "$(ask 'Which invoices need review?')"; info "$(cat /tmp/verify_reply)"
grep -q 'INV-1001' /tmp/verify_reply && ok "list contains INV-1001" || bad "INV-1001 not in the list" "$(cat /tmp/verify_reply)"
 
echo "== 3. Open-ended questions use retrieval + generation + reflection"
gloves=$(id INV_EN_001)
expect_eq "HTTP status" "200" "$(ask 'What unit price was charged for the industrial gloves?' "$gloves")"; info "$(cat /tmp/verify_reply)"
grep -q '"route":"rag"' /tmp/verify_reply && ok "route is rag" || bad "route is not rag"
grep -q '3\.5' /tmp/verify_reply && ok "answer contains the invoice's 3.50 price" || bad "3.50 not in the answer"
for k in answer_relevance groundedness context_relevance; do grep -q "\"$k\"" /tmp/verify_reply && ok "RAG triad score: $k" || bad "missing score $k"; done
expect_eq "filtered retrieval uses only that invoice" "INV-1001" "$(grep -o '"invoice_number":"[^"]*"' /tmp/verify_reply | sort -u | sed 's/.*:"\(.*\)"/\1/' | paste -sd,)"
 
expect_eq "HTTP status" "200" "$(ask 'Why was this invoice flagged for review?' "$gloves")"; info "$(cat /tmp/verify_reply)"
grep -qi 'unit.price\|3\.5' /tmp/verify_reply && ok "the answer comes from the report (unit price discrepancy)" || bad "answer does not mention the unit price discrepancy"
 
expect_eq "HTTP status" "200" "$(ask 'Which invoice came from HafenLogistik and what was its total?')"; info "$(cat /tmp/verify_reply)"
grep -q 'RE-2025-004' /tmp/verify_reply && ok "unfiltered question finds the German invoice" || bad "RE-2025-004 not in the answer"
 
echo "== 4. Redis caches LLM responses"
keys=$(docker compose exec -T redis redis-cli --scan --pattern 'llm:*' | wc -l | tr -d ' ')
[ "$keys" -gt 0 ] && ok "$keys cached responses (llm:<sha256>)" || bad "no llm:* keys in redis"
ttl=$(docker compose exec -T redis redis-cli --scan --pattern 'llm:*' | head -1 | xargs -I{} docker compose exec -T redis redis-cli ttl {} | tr -d '\r')
[ "${ttl:-0}" -gt 0 ] && ok "cached keys expire (ttl ${ttl}s)" || bad "cached key has no expiry"
 
summary
#--------------------------
