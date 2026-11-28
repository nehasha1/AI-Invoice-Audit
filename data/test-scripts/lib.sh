#!/usr/bin/env bash
# Shared helpers for test-scripts/verify_phase*.sh. Source it; never run it directly.
# Requires: docker compose v2, curl, and a populated .env in the repository root.
 
cd "$(dirname "${BASH_SOURCE[0]}")/../.." || exit 1
if [ ! -f .env ]; then
  echo "ERROR: .env not found in $(pwd)" >&2
  exit 1
fi
# Read KEY=VALUE lines literally (sourcing .env as bash breaks on characters like $ & ( ) in passwords).
while IFS='=' read -r key value; do
  value="${value%$'\r'}"
  case "$key" in ''|'#'*) continue ;; esac
  export "$key=$value"
done < .env
 
PASS=0
FAIL=0
 
ok()   { echo "PASS  $1"; PASS=$((PASS + 1)); }
info() { echo "INFO  $1"; }
bad() {
  echo "FAIL  $1"
  if [ -n "${2:-}" ]; then printf '%s\n' "$2" | sed 's/^/        /'; fi
  FAIL=$((FAIL + 1))
}
 
# expect_eq <description> <expected> <actual>
expect_eq() { if [ "$2" = "$3" ]; then ok "$1"; else bad "$1" "expected: [$2]  actual: [$3]"; fi; }
 
# expect_ok <description> <command...>   passes when the command exits 0
expect_ok() {
  local desc=$1; shift
  local out
  if out=$("$@" 2>&1); then ok "$desc"; else bad "$desc" "$out"; fi
}
 
# SQL as the database user inside the postgres container; prints bare values.
pg() { docker compose exec -T postgres psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tA -c "$1" 2>/dev/null; }
 
# The input files must exist on the host: a missing bind-mount source is an error (create_host_path: false).
require_inputs() {
  local f
  for f in "data/ERP_mockdata/vendors.json" "data/ERP_mockdata/sku_master.json" "data/ERP_mockdata/PO Records.json" "config/rules.yaml"; do
    if [ -s "$f" ]; then ok "found $f"; else bad "missing or empty: $f"; fi
  done
  n=$(find data/incoming -maxdepth 1 -type f \( -iname '*.pdf' -o -iname '*.docx' -o -iname '*.png' \) 2>/dev/null | wc -l)
  if [ "$n" -gt 0 ]; then ok "data/incoming has $n invoice files"; else bad "no invoice files in data/incoming"; fi
  if [ "$FAIL" -gt 0 ]; then summary; exit 1; fi
}
# Start services and wait until healthy; on failure print the useful diagnostics and stop.
up_and_wait() {
  if ! timeout 900 docker compose up -d --build --wait "$@"; then
    echo "ERROR: services did not become healthy: $*" >&2
    docker compose ps
    echo "--- postgres init messages:"
    docker compose logs postgres 2>&1 | grep -E "\[init\]|initdb.d|ERROR|FATAL" | head -20
    docker compose logs --tail 40 "$@"
    exit 1
  fi
}
 
# No secret value from .env may appear in an image's history.
no_secrets_in_history() {
  local hist leak="" v val
  hist=$(docker history --no-trunc "$@" 2>&1)
  for v in POSTGRES_PASSWORD AWS_SECRET_ACCESS_KEY AWS_ACCESS_KEY_ID; do
    val="${!v:-}"
    if [ -n "$val" ] && printf '%s' "$hist" | grep -qF -- "$val"; then leak="$leak $v"; fi
  done
  if [ -z "$leak" ]; then ok "no secrets in docker history ($*)"; else bad "secret value found in image history:$leak"; fi
}
 
summary() {
  echo
  echo "Result: $PASS passed, $FAIL failed"
  [ "$FAIL" -eq 0 ]
}
 