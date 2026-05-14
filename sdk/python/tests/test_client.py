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
