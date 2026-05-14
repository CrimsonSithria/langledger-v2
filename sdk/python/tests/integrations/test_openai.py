"""Tests for the OpenAI wrapper. Uses unittest.mock to fake the openai client,
so we don't need a real API key."""
from __future__ import annotations
from unittest.mock import MagicMock
import pytest

pytest.importorskip("openai")  # skip if openai isn't installed


def _fake_completion(content: str = "hello", model: str = "gpt-4"):
    """A minimal stand-in for openai.types.ChatCompletion."""
    obj = MagicMock()
    obj.model_dump.return_value = {
        "id": "chatcmpl-1",
        "model": model,
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": content},
            "finish_reason": "stop",
        }],
        "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
    }
    return obj


def _fake_openai_client(*, is_async: bool = False) -> MagicMock:
    c = MagicMock()
    c.__class__.__name__ = "AsyncOpenAI" if is_async else "OpenAI"
    c.chat = MagicMock()
    c.chat.completions = MagicMock()
    return c


def _fake_ll() -> MagicMock:
    ll = MagicMock()
    ll.default_tenant_id = "default"
    ll.ingest = MagicMock(return_value={"event_id": "x", "payload_hash": "p" * 64, "chain_hash": "c" * 64, "chain_index": 0, "anchor_pending": False})
    async def _aingest(**kwargs):
        return ll.ingest(**kwargs)
    ll.aingest = MagicMock(side_effect=_aingest)
    return ll


def test_wrap_sync_intercepts_chat_completions_create():
    from langledger.integrations.openai import wrap

    openai_client = _fake_openai_client(is_async=False)
    openai_client.chat.completions.create.return_value = _fake_completion("hi")
    ll = _fake_ll()
    wrapped = wrap(openai_client, ll, tenant_id="t-openai")

    resp = wrapped.chat.completions.create(model="gpt-4", messages=[{"role": "user", "content": "say hi"}])
    assert resp.model_dump()["choices"][0]["message"]["content"] == "hi"

    assert ll.ingest.call_count == 1
    call = ll.ingest.call_args
    assert call.kwargs["event_type"] == "llm_call"
    assert call.kwargs["model_name"] == "gpt-4"
    assert call.kwargs["tenant_id"] == "t-openai"
    assert call.kwargs["output_payload"]["content"] == "hi"
    assert call.kwargs["output_payload"]["usage"]["total_tokens"] == 4
    assert call.kwargs["input_payload"]["messages"][0]["content"] == "say hi"


def test_wrap_sync_audits_on_exception():
    from langledger.integrations.openai import wrap

    openai_client = _fake_openai_client(is_async=False)
    openai_client.chat.completions.create.side_effect = RuntimeError("rate limited")
    ll = _fake_ll()
    wrapped = wrap(openai_client, ll)

    with pytest.raises(RuntimeError, match="rate limited"):
        wrapped.chat.completions.create(model="gpt-4", messages=[{"role": "user", "content": "hi"}])

    # Audit still happened, with error output
    assert ll.ingest.call_count == 1
    out = ll.ingest.call_args.kwargs["output_payload"]
    assert out["_error"] == "rate limited"
    assert out["_type"] == "RuntimeError"


def test_wrap_forwards_unrelated_attributes():
    """Embeddings, images, files etc. should pass through untouched."""
    from langledger.integrations.openai import wrap

    openai_client = _fake_openai_client(is_async=False)
    openai_client.embeddings = MagicMock(name="embeddings_handle")
    ll = _fake_ll()
    wrapped = wrap(openai_client, ll)
    # Wrapped client exposes embeddings forwarded from inner
    assert wrapped.embeddings is openai_client.embeddings


def test_wrap_async():
    """Async wrapper goes through aingest."""
    import asyncio
    from langledger.integrations.openai import wrap

    openai_client = _fake_openai_client(is_async=True)
    async def _create(*args, **kwargs):
        return _fake_completion("async hi")
    openai_client.chat.completions.create = _create
    ll = _fake_ll()
    wrapped = wrap(openai_client, ll, tenant_id="t-async")

    async def run():
        return await wrapped.chat.completions.create(model="gpt-4", messages=[{"role": "user", "content": "hi"}])

    resp = asyncio.run(run())
    assert resp.model_dump()["choices"][0]["message"]["content"] == "async hi"
    assert ll.aingest.call_count == 1
    assert ll.aingest.call_args.kwargs["tenant_id"] == "t-async"


def test_wrap_stream_does_not_audit_partial():
    """When stream=True, we don't audit (no complete output yet)."""
    from langledger.integrations.openai import wrap

    openai_client = _fake_openai_client(is_async=False)
    fake_stream = iter([])
    openai_client.chat.completions.create.return_value = fake_stream
    ll = _fake_ll()
    wrapped = wrap(openai_client, ll)
    resp = wrapped.chat.completions.create(model="gpt-4", messages=[{"role": "user", "content": "hi"}], stream=True)
    assert resp is fake_stream
    assert ll.ingest.call_count == 0  # streaming not audited (yet)


def test_wrap_preserves_tool_calls_in_assistant_messages():
    """Regression: tool_calls on an assistant message must NOT be stripped
    from input_payload — that would silently lie about what the assistant
    actually sent in a tool-calling flow."""
    from langledger.integrations.openai import wrap

    openai_client = _fake_openai_client(is_async=False)
    openai_client.chat.completions.create.return_value = _fake_completion("ok")
    ll = _fake_ll()
    wrapped = wrap(openai_client, ll)
    messages = [
        {"role": "user", "content": "what's the weather"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [{
                "id": "call_abc",
                "type": "function",
                "function": {"name": "get_weather", "arguments": '{"city":"NYC"}'},
            }],
        },
        {"role": "tool", "tool_call_id": "call_abc", "content": "72F"},
    ]
    wrapped.chat.completions.create(model="gpt-4", messages=messages)
    audited = ll.ingest.call_args.kwargs["input_payload"]["messages"]
    # All three messages survive
    assert len(audited) == 3
    # The assistant's tool_calls are preserved
    assert audited[1]["tool_calls"][0]["function"]["name"] == "get_weather"
    # The tool result correlates correctly
    assert audited[2]["tool_call_id"] == "call_abc"
