from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text


def make_event(
    trace_id: str | None = None,
    span_id: str | None = None,
    tenant_id: str | None = None,
    event_type: str = "llm_call",
) -> dict:
    """Build a test event with unique trace/span/tenant per call by default.

    Per-test tenant uniqueness matters because chain_index is per-tenant — if
    two tests share a tenant_id and the session rollback doesn't fully isolate
    them, the second test sees stale chain state.
    """
    return {
        "trace_id": trace_id or f"trace-{uuid.uuid4().hex[:12]}",
        "span_id": span_id or f"span-{uuid.uuid4().hex[:8]}",
        "event_type": event_type,
        "timestamp": "2026-05-15T12:00:00.000000Z",
        "model_name": "test-model",
        "tenant_id": tenant_id or f"t-{uuid.uuid4().hex[:8]}",
        "input_payload": {"prompt": "hi"},
        "output_payload": {"completion": "hello"},
        "metadata": {},
    }


@pytest.mark.asyncio
async def test_health(client):
    r = await client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"


@pytest.mark.asyncio
async def test_ingest_single_event(client):
    payload = make_event()
    r = await client.post("/v1/events", json=payload)
    assert r.status_code == 201, r.text
    body = r.json()
    assert "event_id" in body
    assert body["chain_index"] == 0
    assert len(body["payload_hash"]) == 64
    assert len(body["chain_hash"]) == 64


@pytest.mark.asyncio
async def test_ingest_then_get_by_id(client):
    payload = make_event()
    r = await client.post("/v1/events", json=payload)
    assert r.status_code == 201, r.text
    event_id = r.json()["event_id"]

    r2 = await client.get(f"/v1/events/{event_id}")
    assert r2.status_code == 200, r2.text
    rec = r2.json()
    assert rec["event_id"] == event_id
    assert rec["trace_id"] == payload["trace_id"]
    assert rec["span_id"] == payload["span_id"]
    assert rec["tenant_id"] == payload["tenant_id"]
    assert rec["input_payload"] == payload["input_payload"]
    assert rec["output_payload"] == payload["output_payload"]


@pytest.mark.asyncio
async def test_ingest_duplicate_trace_span_409(client):
    payload = make_event()
    r1 = await client.post("/v1/events", json=payload)
    assert r1.status_code == 201, r1.text
    # second post with same trace_id + span_id but a fresh event_id
    dup = dict(payload)
    r2 = await client.post("/v1/events", json=dup)
    assert r2.status_code == 409, r2.text


@pytest.mark.asyncio
async def test_ingest_batch(client):
    events = [make_event() for _ in range(5)]
    r = await client.post("/v1/events/batch", json=events)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["accepted"] == 5
    assert body["rejected"] == 0
    assert len(body["results"]) == 5
    assert body["errors"] == []


@pytest.mark.asyncio
async def test_ingest_batch_with_duplicate(client):
    trace = f"trace-{uuid.uuid4().hex[:12]}"
    span = f"span-{uuid.uuid4().hex[:8]}"
    events = [
        make_event(),
        make_event(trace_id=trace, span_id=span),
        make_event(trace_id=trace, span_id=span),  # duplicate of #2
    ]
    r = await client.post("/v1/events/batch", json=events)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["accepted"] == 2
    assert body["rejected"] == 1
    assert len(body["errors"]) == 1


@pytest.mark.asyncio
async def test_list_events_pagination(client):
    tenant = f"t-{uuid.uuid4().hex[:8]}"
    for _ in range(10):
        r = await client.post("/v1/events", json=make_event(tenant_id=tenant))
        assert r.status_code == 201, r.text

    r = await client.get("/v1/events", params={"tenant_id": tenant, "limit": 5})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 10
    assert len(body["events"]) == 5
    assert body["limit"] == 5


@pytest.mark.asyncio
async def test_list_events_filter_by_tenant(client):
    tenant_a = f"a-{uuid.uuid4().hex[:8]}"
    tenant_b = f"b-{uuid.uuid4().hex[:8]}"
    for _ in range(3):
        await client.post("/v1/events", json=make_event(tenant_id=tenant_a))
    for _ in range(2):
        await client.post("/v1/events", json=make_event(tenant_id=tenant_b))

    r = await client.get("/v1/events", params={"tenant_id": tenant_a})
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 3
    for ev in body["events"]:
        assert ev["tenant_id"] == tenant_a


@pytest.mark.asyncio
async def test_chain_index_increments_per_tenant(client):
    tenant = f"x-{uuid.uuid4().hex[:8]}"
    indices = []
    for _ in range(3):
        r = await client.post("/v1/events", json=make_event(tenant_id=tenant))
        assert r.status_code == 201, r.text
        indices.append(r.json()["chain_index"])
    assert indices == [0, 1, 2]


@pytest.mark.asyncio
async def test_chain_index_independent_across_tenants(client):
    tx = f"x-{uuid.uuid4().hex[:8]}"
    ty = f"y-{uuid.uuid4().hex[:8]}"

    r1 = await client.post("/v1/events", json=make_event(tenant_id=tx))
    assert r1.status_code == 201
    assert r1.json()["chain_index"] == 0

    r2 = await client.post("/v1/events", json=make_event(tenant_id=ty))
    assert r2.status_code == 201
    assert r2.json()["chain_index"] == 0

    r3 = await client.post("/v1/events", json=make_event(tenant_id=tx))
    assert r3.status_code == 201
    assert r3.json()["chain_index"] == 1


@pytest.mark.asyncio
async def test_verify_happy_path(client):
    r = await client.post("/v1/events", json=make_event())
    assert r.status_code == 201, r.text
    event_id = r.json()["event_id"]

    r2 = await client.get(f"/v1/verify/{event_id}")
    assert r2.status_code == 200, r2.text
    body = r2.json()
    assert body["is_valid"] is True
    assert body["layer_1_content"]["valid"] is True
    assert body["layer_2_chain"]["valid"] is True
    assert body["layer_3_anchor"] is None
    assert body["dev_mode"] is True


@pytest.mark.asyncio
async def test_verify_chain_walk(client):
    tenant = f"walk-{uuid.uuid4().hex[:8]}"
    for _ in range(5):
        r = await client.post("/v1/events", json=make_event(tenant_id=tenant))
        assert r.status_code == 201

    r = await client.get("/v1/verify/chain", params={"tenant_id": tenant})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total_events"] == 5
    assert body["valid_events"] == 5
    assert body["invalid_events"] == 0


@pytest.mark.asyncio
async def test_verify_detects_tampering(client, db_session):
    r = await client.post("/v1/events", json=make_event())
    assert r.status_code == 201, r.text
    event_id = r.json()["event_id"]

    # Tamper directly via the shared db_session: change input_payload.
    await db_session.execute(
        text("UPDATE events SET input_payload = CAST(:p AS jsonb) WHERE event_id = CAST(:eid AS uuid)"),
        {"p": '{"prompt": "a lie"}', "eid": event_id},
    )
    await db_session.flush()

    r2 = await client.get(f"/v1/verify/{event_id}")
    assert r2.status_code == 200, r2.text
    body = r2.json()
    assert body["is_valid"] is False
    assert body["layer_1_content"]["valid"] is False
    detail = body["layer_1_content"].get("detail") or {}
    # Stored payload_hash and recomputed should now differ.
    assert detail.get("stored") != detail.get("recomputed")


@pytest.mark.asyncio
async def test_verify_404(client):
    random_id = uuid.uuid4()
    r = await client.get(f"/v1/verify/{random_id}")
    assert r.status_code == 404
