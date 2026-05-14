"""HTTP client tests using respx to mock the ingester."""
from __future__ import annotations

import os
from datetime import datetime, timezone
from unittest.mock import patch

import httpx
import pytest
import respx

from langledger import (
    FailMode,
    IngestError,
    LangledgerClient,
    NetworkError,
    ValidationError,
)


def _receipt(event_id: str = "00000000-0000-0000-0000-000000000001") -> dict:
    return {
        "event_id": event_id,
        "payload_hash": "a" * 64,
        "chain_hash": "b" * 64,
        "prev_chain_hash": "c" * 64,
        "tenant_id": "default",
    }


def _ingest_kwargs(**overrides) -> dict:
    base = dict(
        trace_id="t" * 32,
        span_id="s" * 16,
        event_type="llm_call",
        input_payload={"prompt": "hi"},
        output_payload={"completion": "hello"},
        model_name="gpt-4o",
        timestamp=datetime(2026, 5, 15, 12, 0, 0, tzinfo=timezone.utc),
    )
    base.update(overrides)
    return base


def test_client_init_from_env():
    with patch.dict(os.environ, {
        "LANGLEDGER_SDK_URL": "https://ledger.test.example",
        "LANGLEDGER_SDK_API_KEY": "ll-env-key",
    }, clear=False):
        c = LangledgerClient()
        try:
            assert c.url == "https://ledger.test.example"
            assert c.api_key == "ll-env-key"
        finally:
            c.close()


@respx.mock
def test_ingest_happy_path():
    route = respx.post("https://ll.test/v1/events").mock(
        return_value=httpx.Response(201, json=_receipt())
    )
    with LangledgerClient(url="https://ll.test", api_key="k") as c:
        result = c.ingest(**_ingest_kwargs())
    assert route.called
    assert result["event_id"] == "00000000-0000-0000-0000-000000000001"
    assert result["payload_hash"] == "a" * 64


@respx.mock
def test_ingest_open_mode_swallows_5xx():
    respx.post("https://ll.test/v1/events").mock(
        return_value=httpx.Response(500, text="boom")
    )
    with LangledgerClient(url="https://ll.test", fail_mode=FailMode.OPEN) as c:
        result = c.ingest(**_ingest_kwargs())
    assert result is None


@respx.mock
def test_ingest_closed_mode_raises_on_5xx():
    respx.post("https://ll.test/v1/events").mock(
        return_value=httpx.Response(500, text="boom")
    )
    with LangledgerClient(url="https://ll.test", fail_mode=FailMode.CLOSED) as c:
        with pytest.raises(IngestError) as ei:
            c.ingest(**_ingest_kwargs())
    assert ei.value.status_code == 500
    assert "boom" in ei.value.body


@respx.mock
def test_ingest_open_mode_swallows_connect_error():
    respx.post("https://ll.test/v1/events").mock(
        side_effect=httpx.ConnectError("nope")
    )
    with LangledgerClient(url="https://ll.test", fail_mode=FailMode.OPEN) as c:
        result = c.ingest(**_ingest_kwargs())
    assert result is None


@respx.mock
def test_ingest_closed_mode_raises_network_error():
    respx.post("https://ll.test/v1/events").mock(
        side_effect=httpx.ConnectError("nope")
    )
    with LangledgerClient(url="https://ll.test", fail_mode=FailMode.CLOSED) as c:
        with pytest.raises(NetworkError):
            c.ingest(**_ingest_kwargs())


def test_ingest_naive_timestamp_raises_validation_error():
    with LangledgerClient(url="https://ll.test") as c:
        with pytest.raises(ValidationError):
            c.ingest(**_ingest_kwargs(timestamp=datetime(2026, 5, 15, 12, 0, 0)))


@respx.mock
def test_ingest_batch_happy_path():
    route = respx.post("https://ll.test/v1/events/batch").mock(
        return_value=httpx.Response(201, json={"accepted": 2, "receipts": [_receipt(), _receipt()]})
    )
    with LangledgerClient(url="https://ll.test") as c:
        result = c.ingest_batch([
            {"event_type": "a"}, {"event_type": "b"},
        ])
    assert route.called
    assert result["accepted"] == 2


@respx.mock
def test_health():
    respx.get("https://ll.test/health").mock(
        return_value=httpx.Response(200, json={"status": "ok"})
    )
    with LangledgerClient(url="https://ll.test") as c:
        assert c.health() == {"status": "ok"}


def test_context_manager_closes_httpx():
    c = LangledgerClient(url="https://ll.test")
    with c:
        assert not c._client.is_closed
    assert c._client.is_closed


@respx.mock
async def test_aingest_happy_path():
    route = respx.post("https://ll.test/v1/events").mock(
        return_value=httpx.Response(201, json=_receipt())
    )
    async with LangledgerClient(url="https://ll.test") as c:
        result = await c.aingest(**_ingest_kwargs())
    assert route.called
    assert result["event_id"] == "00000000-0000-0000-0000-000000000001"


@respx.mock
async def test_aingest_open_mode_swallows_5xx():
    respx.post("https://ll.test/v1/events").mock(
        return_value=httpx.Response(503, text="bad")
    )
    async with LangledgerClient(url="https://ll.test", fail_mode=FailMode.OPEN) as c:
        result = await c.aingest(**_ingest_kwargs())
    assert result is None


@respx.mock
async def test_aingest_closed_mode_raises_network_error():
    respx.post("https://ll.test/v1/events").mock(
        side_effect=httpx.ConnectError("nope")
    )
    async with LangledgerClient(url="https://ll.test", fail_mode=FailMode.CLOSED) as c:
        with pytest.raises(NetworkError):
            await c.aingest(**_ingest_kwargs())


# ---------- Public read API ----------


@respx.mock
def test_get_event():
    eid = "11111111-1111-1111-1111-111111111111"
    respx.get(f"https://ll.test/v1/events/{eid}").mock(
        return_value=httpx.Response(200, json={"event_id": eid, "trace_id": "t", "span_id": "s"})
    )
    with LangledgerClient(url="https://ll.test") as c:
        ev = c.get_event(eid)
    assert ev["event_id"] == eid


@respx.mock
def test_get_event_404_raises_ingest_error():
    respx.get("https://ll.test/v1/events/missing").mock(
        return_value=httpx.Response(404, text="not found")
    )
    with LangledgerClient(url="https://ll.test") as c:
        with pytest.raises(IngestError):
            c.get_event("missing")


@respx.mock
def test_list_events_with_filters():
    respx.get("https://ll.test/v1/events").mock(
        return_value=httpx.Response(200, json={"events": [], "total": 0, "limit": 10, "offset": 5})
    )
    with LangledgerClient(url="https://ll.test") as c:
        result = c.list_events(tenant_id="t1", trace_id="trace-x", event_type="llm_call", limit=10, offset=5)
    assert result["limit"] == 10
    # Verify the query params actually got sent
    call = respx.calls[-1]
    assert "tenant_id=t1" in str(call.request.url)
    assert "trace_id=trace-x" in str(call.request.url)
    assert "event_type=llm_call" in str(call.request.url)


@respx.mock
def test_verify_event():
    eid = "22222222-2222-2222-2222-222222222222"
    respx.get(f"https://ll.test/v1/verify/{eid}").mock(
        return_value=httpx.Response(200, json={
            "event_id": eid, "is_valid": True,
            "layer_1_content": {"valid": True, "error": None, "detail": {}},
            "layer_2_chain": {"valid": True, "error": None, "detail": {}},
            "layer_3_anchor": None, "layer_4_public_merkle": None,
            "dev_mode": True, "anchor_backend": None,
            "pending_public_anchor": False, "verified_at": "2026-05-15T12:00:00Z",
        })
    )
    with LangledgerClient(url="https://ll.test") as c:
        v = c.verify_event(eid)
    assert v["is_valid"] is True


@respx.mock
def test_verify_chain():
    respx.get("https://ll.test/v1/verify/chain").mock(
        return_value=httpx.Response(200, json={
            "total_events": 3, "valid_events": 3, "invalid_events": 0,
            "first_failure_index": None, "failures": [], "verified_at": "2026-05-15T12:00:00Z",
        })
    )
    with LangledgerClient(url="https://ll.test") as c:
        r = c.verify_chain(tenant_id="my-tenant")
    assert r["total_events"] == 3
    assert "tenant_id=my-tenant" in str(respx.calls[-1].request.url)


# ---------- Read-helper transport failures wrap as NetworkError ----------


@respx.mock
def test_get_event_transport_error_raises_network_error():
    """Reviewer-flagged regression: read helpers must wrap raw httpx
    exceptions as NetworkError, not leak them to the caller."""
    respx.get("https://ll.test/v1/events/eid").mock(side_effect=httpx.ConnectError("network down"))
    with LangledgerClient(url="https://ll.test") as c:
        with pytest.raises(NetworkError):
            c.get_event("eid")


@respx.mock
def test_list_events_transport_error_raises_network_error():
    respx.get("https://ll.test/v1/events").mock(side_effect=httpx.ReadTimeout("slow"))
    with LangledgerClient(url="https://ll.test") as c:
        with pytest.raises(NetworkError):
            c.list_events()


@respx.mock
def test_verify_event_transport_error_raises_network_error():
    respx.get("https://ll.test/v1/verify/eid").mock(side_effect=httpx.ConnectError("down"))
    with LangledgerClient(url="https://ll.test") as c:
        with pytest.raises(NetworkError):
            c.verify_event("eid")


@respx.mock
def test_verify_chain_uses_default_tenant_id():
    """Reviewer-flagged regression: verify_chain must fall back to
    self.default_tenant_id, not the hardcoded 'default' string."""
    respx.get("https://ll.test/v1/verify/chain").mock(
        return_value=httpx.Response(200, json={
            "total_events": 0, "valid_events": 0, "invalid_events": 0,
            "first_failure_index": None, "failures": [],
            "verified_at": "2026-05-15T12:00:00Z",
        })
    )
    with LangledgerClient(url="https://ll.test", default_tenant_id="acme") as c:
        c.verify_chain()  # no explicit tenant
    assert "tenant_id=acme" in str(respx.calls[-1].request.url)
