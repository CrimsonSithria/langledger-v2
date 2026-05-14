"""Tests for the @observe decorator."""
from __future__ import annotations

import httpx
import pytest
import respx

from langledger import LangledgerClient, observe, new_span


def _make_client() -> LangledgerClient:
    return LangledgerClient(url="https://ll.test", api_key="k")


def _mock_ingest_capture():
    """Mock /v1/events so every POST body is captured for inspection."""
    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json as _json
        captured.append(_json.loads(request.content))
        return httpx.Response(201, json={
            "event_id": "00000000-0000-0000-0000-000000000001",
            "payload_hash": "a" * 64,
            "chain_hash": "b" * 64,
        })

    respx.post("https://ll.test/v1/events").mock(side_effect=handler)
    return captured


@respx.mock
def test_observe_sync_function():
    captured = _mock_ingest_capture()
    client = _make_client()

    @observe(client, event_type="agent_decision")
    def add(a, b):
        return a + b

    assert add(2, 3) == 5
    client.close()
    assert len(captured) == 1
    body = captured[0]
    assert body["event_type"] == "agent_decision"
    assert body["input_payload"] == {"args": [2, 3], "kwargs": {}}
    assert body["output_payload"] == {"result": 5}
    assert "latency_ms" in body


@respx.mock
async def test_observe_async_function():
    captured = _mock_ingest_capture()
    client = _make_client()

    @observe(client, event_type="agent_decision")
    async def aadd(a, b):
        return a + b

    assert await aadd(2, 3) == 5
    await client.aclose()
    assert len(captured) == 1
    body = captured[0]
    assert body["output_payload"] == {"result": 5}


@respx.mock
def test_observe_captures_exception():
    captured = _mock_ingest_capture()
    client = _make_client()

    @observe(client, event_type="agent_decision")
    def boom():
        raise ValueError("nope")

    with pytest.raises(ValueError):
        boom()
    client.close()
    assert len(captured) == 1
    body = captured[0]
    out = body["output_payload"]
    assert out["_error"] == "nope"
    assert out["_type"] == "ValueError"


@respx.mock
def test_observe_propagates_trace_id():
    captured = _mock_ingest_capture()
    client = _make_client()

    @observe(client, event_type="inner")
    def inner():
        return "x"

    @observe(client, event_type="outer")
    def outer():
        return inner()

    outer()
    client.close()
    assert len(captured) == 2
    # Both events share the trace_id but have distinct span_ids
    trace_ids = {e["trace_id"] for e in captured}
    span_ids = {e["span_id"] for e in captured}
    assert len(trace_ids) == 1
    assert len(span_ids) == 2


@respx.mock
def test_observe_capture_args_false_skips_args():
    captured = _mock_ingest_capture()
    client = _make_client()

    @observe(client, event_type="agent_decision", capture_args=False)
    def fn(secret):
        return "ok"

    fn("super-secret")
    client.close()
    assert captured[0]["input_payload"] == {}


@respx.mock
def test_observe_capture_result_false_skips_result():
    captured = _mock_ingest_capture()
    client = _make_client()

    @observe(client, event_type="agent_decision", capture_result=False)
    def fn():
        return "sensitive"

    fn()
    client.close()
    assert captured[0]["output_payload"] == {}


@respx.mock
def test_observe_serializes_pydantic_models():
    pyd = pytest.importorskip("pydantic")
    captured = _mock_ingest_capture()
    client = _make_client()

    class Req(pyd.BaseModel):
        prompt: str
        n: int

    @observe(client, event_type="llm_call")
    def fn(req: Req):
        return req

    fn(Req(prompt="hi", n=3))
    client.close()
    body = captured[0]
    # Args captured as model_dump()
    assert body["input_payload"]["args"][0] == {"prompt": "hi", "n": 3}
    # Result also dumped
    assert body["output_payload"]["result"] == {"prompt": "hi", "n": 3}


@respx.mock
def test_observe_falls_back_to_repr():
    captured = _mock_ingest_capture()
    client = _make_client()

    class Exotic:
        __slots__ = ()
        def __repr__(self):
            return "<Exotic instance>"

    @observe(client, event_type="agent_decision")
    def fn(x):
        return x

    fn(Exotic())
    client.close()
    body = captured[0]
    # No __dict__, no model_dump → falls through to repr
    assert body["input_payload"]["args"][0] == "<Exotic instance>"
    assert body["output_payload"]["result"] == "<Exotic instance>"
