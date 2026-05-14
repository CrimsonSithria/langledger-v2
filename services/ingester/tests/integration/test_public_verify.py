"""Integration tests for /public/verify/{event_id}.

Validates:
- The response NEVER contains payload data (input_payload, output_payload,
  metadata, model_name).
- Returns 404 with error_code='not_found' for unknown event_ids.
- Honors the per-IP rate limit (60/hour) and returns the structured
  error envelope on the 61st request.
- In dev_mode (NullAnchor), Layer 3 is None and is_valid = L1 AND L2.
"""
from __future__ import annotations

import uuid

import pytest


def _event(tenant: str) -> dict:
    return {
        "trace_id": f"trace-{uuid.uuid4().hex[:12]}",
        "span_id": f"span-{uuid.uuid4().hex[:8]}",
        "event_type": "llm_call",
        "timestamp": "2026-05-15T12:00:00.000000Z",
        "tenant_id": tenant,
        "input_payload": {"q": "what is the secret"},
        "output_payload": {"a": "top-secret PII answer"},
        "metadata": {"sensitive": True},
        "model_name": "gpt-redacted",
    }


@pytest.mark.asyncio
async def test_public_verify_returns_redacted_view(client):
    """POST an event, GET /public/verify/{id}, assert no payloads leaked."""
    tenant = f"t-{uuid.uuid4().hex[:8]}"
    r = await client.post("/v1/events", json=_event(tenant))
    assert r.status_code == 201, r.text
    body = r.json()
    event_id = body["event_id"]

    v = await client.get(f"/public/verify/{event_id}")
    assert v.status_code == 200, v.text
    out = v.json()

    # MUST contain proof fields
    assert out["event_id"] == event_id
    assert "payload_hash" in out and len(out["payload_hash"]) == 64
    assert "chain_hash" in out and len(out["chain_hash"]) == 64
    assert "prev_chain_hash" in out
    assert out["layer_1_content"]["valid"] is True
    assert out["layer_2_chain"]["valid"] is True
    assert out["is_valid"] is True

    # MUST NOT contain any payload data
    for forbidden in ("input_payload", "output_payload", "metadata", "model_name"):
        assert forbidden not in out, f"public response leaked {forbidden}"

    # Also assert no payload values appear anywhere in the serialized response
    raw = v.text
    assert "what is the secret" not in raw
    assert "top-secret" not in raw
    assert "gpt-redacted" not in raw


@pytest.mark.asyncio
async def test_public_verify_404(client):
    """Unknown event_id returns 404 with structured error envelope."""
    bogus = uuid.uuid4()
    r = await client.get(f"/public/verify/{bogus}")
    assert r.status_code == 404
    body = r.json()
    assert body["error_code"] == "not_found"
    assert "message" in body
    assert "request_id" in body
    assert "timestamp" in body


@pytest.mark.asyncio
async def test_public_verify_dev_mode_layer3_none(client):
    """With NullAnchor (dev_mode), Layer 3 is None and dev_mode=True."""
    tenant = f"t-{uuid.uuid4().hex[:8]}"
    r = await client.post("/v1/events", json=_event(tenant))
    assert r.status_code == 201
    event_id = r.json()["event_id"]

    v = await client.get(f"/public/verify/{event_id}")
    assert v.status_code == 200
    out = v.json()
    assert out["dev_mode"] is True
    assert out["layer_3_anchor"] is None
    assert out["anchor_backend"] is None
    assert out["anchor_receipt"] is None
    assert out["is_valid"] is True


@pytest.mark.asyncio
async def test_public_verify_rate_limited(client, app):
    """61st request in the hour hits the 60/hour limit -> 429 envelope."""
    tenant = f"t-{uuid.uuid4().hex[:8]}"
    r = await client.post("/v1/events", json=_event(tenant))
    assert r.status_code == 201
    event_id = r.json()["event_id"]

    # Reset so we're definitely starting from 0 for this test
    app.state.limiter.reset()

    # First 60 should succeed
    last_ok = None
    for i in range(60):
        resp = await client.get(f"/public/verify/{event_id}")
        if resp.status_code != 200:
            pytest.fail(f"request {i + 1} unexpectedly failed: {resp.status_code} {resp.text}")
        last_ok = resp
    assert last_ok is not None

    # 61st must be 429 with the structured envelope
    over = await client.get(f"/public/verify/{event_id}")
    assert over.status_code == 429, over.text
    body = over.json()
    assert body["error_code"] == "rate_limited"
    assert "message" in body
    assert "request_id" in body
    # Retry-After header should be present
    assert over.headers.get("retry-after") == "60"
