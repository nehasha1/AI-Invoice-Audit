 
# -----------------
#!/usr/bin/env bash
# Phase 2: mock-erp image, API contract, non-root, no secrets in layers.
# Usage: ./test-scripts/verify_phase2.sh [--failfast]
#   --failfast  stops postgres to prove mock-erp refuses to start broken (restores afterwards)
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
 
BASE=http://localhost:8001
IMAGE=invoice-mock-erp:1.0
 
echo "== 1. Build and start"
require_inputs
up_and_wait postgres mock-erp
docker compose ps
 
echo "== 2. Image"
expect_ok "image $IMAGE exists" docker image inspect "$IMAGE"
info "image size: $(( $(docker image inspect --format '{{.Size}}' "$IMAGE") / 1000000 )) MB"
expect_eq "image runs as user 'app'" "app" "$(docker image inspect --format '{{.Config.User}}' "$IMAGE")"
expect_eq "container process is not root (uid)" "10001" "$(docker compose exec -T mock-erp id -u | tr -d '\r')"
no_secrets_in_history "$IMAGE"
expect_eq "container healthcheck" "healthy" "$(docker inspect --format '{{.State.Health.Status}}' "$(docker compose ps -q mock-erp)")"
 
echo "== 3. API contract (host 8001 -> container 8000)"
expect_ok "GET /health" bash -c "curl -fsS $BASE/health | grep -q '\"status\":\"ok\"'"
po=$(curl -sS "$BASE/po/PO-1003")
echo "$po" | grep -q '"vendor_id":"VEND-003"'          && ok "PO-1003 vendor_id"            || bad "PO-1003 vendor_id" "$po"
expect_eq "PO-1003 has 2 line items" "2" "$(echo "$po" | grep -o '"item_code"' | wc -l | tr -d ' ')"
echo "$po" | grep -q '"description":"Cajas de carton"' && ok "PO-1003 description"          || bad "PO-1003 description" "$po"
echo "$po" | grep -q '"currency":"EUR"'                && ok "PO-1003 line currency EUR"    || bad "PO-1003 currency" "$po"
echo "$po" | grep -q '"unit_price":"2.5000"'           && ok "unit_price is an exact string" || bad "PO-1003 unit_price" "$po"
expect_eq "PO-1001 has 3 line items" "3" "$(curl -sS $BASE/po/PO-1001 | grep -o '"item_code"' | wc -l | tr -d ' ')"
expect_eq "unknown PO -> 404"     "404" "$(curl -s -o /dev/null -w '%{http_code}' $BASE/po/NOPE)"
expect_eq "unknown vendor -> 404" "404" "$(curl -s -o /dev/null -w '%{http_code}' $BASE/vendor/VEND-999)"
expect_eq "unknown SKU -> 404"    "404" "$(curl -s -o /dev/null -w '%{http_code}' $BASE/sku/SKU-999)"
vendor=$(curl -sS "$BASE/vendor/VEND-003")
echo "$vendor" | grep -q 'Transporte Ibérico S.A.' && ok "vendor name (UTF-8)" || bad "vendor name" "$vendor"
echo "$vendor" | grep -q '"currency":"EUR"'         && ok "vendor currency"     || bad "vendor currency" "$vendor"
sku=$(curl -sS "$BASE/sku/SKU-201")
echo "$sku" | grep -q '"gst_rate":"10.00"' && ok "SKU-201 gst_rate" || bad "SKU-201 gst_rate" "$sku"
echo "$sku" | grep -q '"uom":"box"'        && ok "SKU-201 uom"      || bad "SKU-201 uom" "$sku"
expect_eq "no list endpoint (GET /vendor -> 404)" "404" "$(curl -s -o /dev/null -w '%{http_code}' $BASE/vendor)"
 
echo "== 4. Networking"
expect_ok "mock-erp resolves 'postgres' by service name" docker compose exec -T mock-erp python -c "import socket; socket.gethostbyname('postgres')"
 
if [ "${1:-}" = "--failfast" ]; then
  echo "== 5. Fail-fast when PostgreSQL is unreachable"
  docker compose stop postgres
  docker compose up -d --no-deps --force-recreate mock-erp
  info "waiting 50s for the connection timeout..."; sleep 50
  logs=$(docker compose logs --no-log-prefix --tail 60 mock-erp 2>&1)
  printf '%s' "$logs" | grep -q "Cannot connect to PostgreSQL" && ok "log states clearly that the database is unreachable" || bad "expected 'Cannot connect to PostgreSQL' in logs" "$logs"
  state=$(docker inspect --format '{{.State.Health.Status}}' "$(docker compose ps -q mock-erp)" 2>/dev/null)
  [ "$state" != "healthy" ] && ok "mock-erp is not healthy (state: ${state:-not running})" || bad "mock-erp healthy without a database"
  info "restoring"; up_and_wait postgres mock-erp
fi
 
summary