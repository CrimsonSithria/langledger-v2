#!/usr/bin/env bash
set -euo pipefail
HOST="${HOST:-http://localhost:8000}"
PG_URL="${DATABASE_URL_PSQL:-postgresql://langledger:langledger@localhost:5432/langledger}"
echo "==> Tamper demo"

echo "[1] Ingesting event..."
TRACE_ID="trace-tamper-$(date +%s)"
RESP=$(curl -fsS -X POST "$HOST/v1/events" \
  -H 'content-type: application/json' \
  -d "{\"trace_id\":\"$TRACE_ID\",\"span_id\":\"span-1\",\"event_type\":\"llm_call\",\"timestamp\":\"2026-05-15T12:00:00.000000Z\",\"tenant_id\":\"tamper-demo\",\"input_payload\":{\"prompt\":\"the truth\"},\"output_payload\":{\"completion\":\"42\"},\"metadata\":{}}")
EVENT_ID=$(echo "$RESP" | python3 -c "import json,sys;print(json.load(sys.stdin)['event_id'])")
if ! [[ "$EVENT_ID" =~ ^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$ ]]; then
  echo "ERROR: ingest returned malformed event_id: $EVENT_ID" >&2
  exit 1
fi
echo "Event ID: $EVENT_ID"

echo "[2] Verify (should be valid)..."
curl -fsS "$HOST/v1/verify/$EVENT_ID" | python3 -c "import json,sys;d=json.load(sys.stdin);print(f'is_valid={d[\"is_valid\"]}  L1={d[\"layer_1_content\"][\"valid\"]}  L2={d[\"layer_2_chain\"][\"valid\"]}')"

echo "[3] Tampering with input_payload in PG directly..."
psql "$PG_URL" -c "UPDATE events SET input_payload = '{\"prompt\": \"a lie\"}' WHERE event_id = '$EVENT_ID';"

echo "[4] Verify again (should be INVALID)..."
curl -fsS "$HOST/v1/verify/$EVENT_ID" | python3 -c "import json,sys;d=json.load(sys.stdin);print(f'is_valid={d[\"is_valid\"]}  L1={d[\"layer_1_content\"][\"valid\"]}  L2={d[\"layer_2_chain\"][\"valid\"]}')"

echo "==> Tamper detection works if L1 went from True → False"
