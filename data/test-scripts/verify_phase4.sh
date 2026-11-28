#----------------------
#!/usr/bin/env bash
# Phase 4: agent image, startup, /health, name resolution, mounts, checkpoint tables.
# Usage: ./test-scripts/verify_phase4.sh [--failfast]
#   --failfast  stops qdrant to prove the agent refuses to start broken (restores afterwards)
# Note: the agent processes the invoices in data/incoming on start, which calls Bedrock.
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
 
IMAGE=invoice-agent:1.0
 
echo "== 1. Build and start (agent waits for postgres, qdrant, redis, mock-erp)"
require_inputs
up_and_wait postgres qdrant redis mock-erp agent
docker compose ps
 
echo "== 2. Image"
size=$(docker image inspect --format '{{.Size}}' "$IMAGE")
info "image size: $((size / 1000000)) MB"
[ "$size" -lt 1500000000 ] && ok "image is under 1.5 GB" || bad "image is $((size / 1000000)) MB (limit ~1500 MB)"
expect_eq "image runs as user 'app'" "app" "$(docker image inspect --format '{{.Config.User}}' "$IMAGE")"
expect_eq "container process is not root (uid)" "10001" "$(docker compose exec -T agent id -u | tr -d '\r')"
no_secrets_in_history "$IMAGE"
expect_eq "container healthcheck" "healthy" "$(docker inspect --format '{{.State.Health.Status}}' "$(docker compose ps -q agent)")"
 
echo "== 3. /health (host 8000 -> container 8000)"
health=$(curl -sS http://localhost:8000/health); info "$health"
echo "$health" | grep -q '"status":"ok"' && ok "status ok" || bad "status not ok" "$health"
for dep in postgres qdrant redis mock-erp; do
  echo "$health" | grep -q "\"$dep\":\"ok\"" && ok "dependency $dep ok" || bad "dependency $dep not ok"
done
 
echo "== 4. OS packages and networking"
langs=$(docker compose exec -T agent tesseract --list-langs 2>&1)
for l in eng spa deu; do printf '%s' "$langs" | grep -qx "$l" && ok "tesseract language pack $l" || bad "tesseract language pack $l missing" "$langs"; done
expect_ok "pdftoppm (poppler) installed" docker compose exec -T agent pdftoppm -v
for h in postgres qdrant redis mock-erp; do
  expect_ok "agent resolves '$h' by service name" docker compose exec -T agent python -c "import socket; socket.gethostbyname('$h')"
done
 
echo "== 5. Mounts"
expect_ok "invoices visible in /data/incoming" docker compose exec -T agent sh -c 'ls /data/incoming | grep -q .'
if docker compose exec -T agent sh -c 'touch /data/incoming/.probe' >/dev/null 2>&1; then bad "incoming/ is writable (must be read-only)"; else ok "incoming/ is read-only"; fi
expect_ok "rules.yaml mounted" docker compose exec -T agent test -r /app/config/rules.yaml
expect_ok "translate prompt mounted" docker compose exec -T agent test -r /app/config/prompts/translate.yaml
 
echo "== 6. LangGraph checkpoint tables"
n=$(pg "SELECT count(*) FROM information_schema.tables WHERE table_schema='langgraph'")
[ "${n:-0}" -ge 4 ] && ok "schema langgraph has $n tables" || bad "schema langgraph has ${n:-0} tables (expected >= 4)"
expect_eq "no checkpoint tables in public" "0" "$(pg "SELECT count(*) FROM information_schema.tables WHERE table_schema='public' AND table_name LIKE 'checkpoint%'")"
 
if [ "${1:-}" = "--failfast" ]; then
  echo "== 7. Fail-fast when qdrant is down"
  docker compose stop qdrant
  docker compose up -d --no-deps --force-recreate agent
  info "waiting 50s for the dependency timeout..."; sleep 50
  logs=$(docker compose logs --no-log-prefix --tail 80 agent 2>&1)
  printf '%s' "$logs" | grep -q "Dependencies unavailable" && ok "log says dependencies are unavailable" || bad "expected 'Dependencies unavailable' in logs" "$logs"
  printf '%s' "$logs" | grep -q "qdrant" && ok "log names qdrant" || bad "log does not name qdrant"
  state=$(docker inspect --format '{{.State.Health.Status}}' "$(docker compose ps -q agent)" 2>/dev/null)
  [ "$state" != "healthy" ] && ok "agent is not healthy (state: ${state:-not running})" || bad "agent healthy without qdrant"
  info "restoring"; up_and_wait qdrant agent
fi
 
summary