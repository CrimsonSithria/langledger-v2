#!/usr/bin/env bash
set -euo pipefail
HOST="${HOST:-http://localhost:8000}"
echo "==> Smoke test against $HOST"

echo "[1] /health"
curl -fsS "$HOST/health" | python3 -m json.tool

echo "[2] POST /v1/events"
TRACE_ID="trace-smoke-$(date +%s)"
RESP=$(curl -fsS -X POST "$HOST/v1/events" \
  -H 'content-type: application/json' \
  -d "$(cat <<EOF
{
  "trace_id": "$TRACE_ID",
  "span_id": "span-smoke-1",
  "event_type": "llm_call",
  "timestamp": "2026-05-15T12:00:00.000000Z",
  "model_name": "smoke-model",
  "tenant_id": "smoke",
  "input_payload": {"prompt": "hello"},
  "output_payload": {"completion": "world"},
  "metadata": {}
}
EOF
)")
echo "$RESP" | python3 -m json.tool
EVENT_ID=$(echo "$RESP" | python3 -c "import json,sys;print(json.load(sys.stdin)['event_id'])")

echo "[3] GET /v1/events/$EVENT_ID"
curl -fsS "$HOST/v1/events/$EVENT_ID" | python3 -m json.tool

echo "[4] GET /v1/verify/$EVENT_ID"
VERIFY=$(curl -fsS "$HOST/v1/verify/$EVENT_ID")
echo "$VERIFY" | python3 -m json.tool
IS_VALID=$(echo "$VERIFY" | python3 -c "import json,sys;print(json.load(sys.stdin)['is_valid'])")
test "$IS_VALID" = "True" || { echo "verify returned is_valid=$IS_VALID"; exit 1; }

echo "[5] GET /v1/verify/chain?tenant_id=smoke"
curl -fsS "$HOST/v1/verify/chain?tenant_id=smoke" | python3 -m json.tool

echo "==> All smoke checks passed"
