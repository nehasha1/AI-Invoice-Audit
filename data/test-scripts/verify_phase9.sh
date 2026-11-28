#!/usr/bin/env bash
# Phase 9: the dashboard container. The browser walkthrough at the end is manual.
# Usage: ./test-scripts/verify_phase9.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
 
IMAGE=invoice-ui:1.0
up_and_wait postgres qdrant redis mock-erp agent streamlit-ui
docker compose ps
 
echo "== 1. Image and container"
size=$(docker image inspect --format '{{.Size}}' "$IMAGE"); info "image size: $((size / 1000000)) MB"
expect_eq "image runs as user 'app'" "app" "$(docker image inspect --format '{{.Config.User}}' "$IMAGE")"
expect_eq "process is not root (uid)" "10001" "$(docker compose exec -T streamlit-ui id -u | tr -d '\r')"
no_secrets_in_history "$IMAGE"
expect_eq "container healthcheck" "healthy" "$(docker inspect --format '{{.State.Health.Status}}' "$(docker compose ps -q streamlit-ui)")"
 
echo "== 2. Reachable from the host and bound to 0.0.0.0"
expect_eq "GET :8501/_stcore/health" "ok" "$(curl -fsS http://localhost:8501/_stcore/health)"
expect_ok "GET :8501/ serves the app" curl -fsS http://localhost:8501/
 
echo "== 3. Service-name networking (no localhost between containers)"
expect_ok "ui resolves 'agent'" docker compose exec -T streamlit-ui python -c "import socket; socket.gethostbyname('agent')"
expect_ok "ui reaches the agent health endpoint" docker compose exec -T streamlit-ui python -c "import httpx,os; httpx.get(os.environ['AGENT_URL']+'/health').raise_for_status()"
expect_eq "AGENT_URL" "http://agent:8000" "$(docker compose exec -T streamlit-ui printenv AGENT_URL | tr -d '\r')"
expect_ok "ui reads the audit trail from PostgreSQL" docker compose exec -T streamlit-ui python -c "
import os, psycopg
psycopg.connect(host=os.environ['DB_HOST'], dbname=os.environ['POSTGRES_DB'], user=os.environ['POSTGRES_USER'], password=os.environ['POSTGRES_PASSWORD']).execute('SELECT count(*) FROM audit.invoice_audit')"
 
summary
 
cat <<'EOF'
 
== Manual walkthrough (http://<vm-address>:8501)
 1. Invoices: the table lists every invoice with its recommendation (Approve / Needs review / Reject).
 2. Open INV_EN_006_malformed.pdf: the report shows missing invoice number and currency.
 3. Enter invoice number INV-1006 and currency INR, type your name, click "Save corrections and re-validate":
    the message shows the new recommendation (Approve) and the correction appears under "Correction history".
 4. Ask a question: "How many invoices were rejected?" (answered from the database) and
    "Why was INV-1001 flagged?" (answer + three RAG scores + sources).
EOF
