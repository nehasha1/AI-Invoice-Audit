#---------------------
#!/usr/bin/env bash
# Phase 3: discovery. Dumps what the extractor reads from the real invoices (no database, no LLM).
# Usage: ./test-scripts/verify_phase3.sh      Output: ./discovery_console.txt and ./discovery_out/*.txt -> send both back.
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
 
require_inputs
up_and_wait postgres qdrant redis mock-erp agent
 
echo "== incoming/ as seen by the agent"
docker compose exec -T agent ls -la /data/incoming
 
echo "== discovery"
docker compose exec -T agent python -m app.discovery | tee discovery_console.txt
rm -rf discovery_out
docker compose cp agent:/tmp/discovery ./discovery_out
echo; echo "Copied to ./discovery_out:"; ls -la discovery_out