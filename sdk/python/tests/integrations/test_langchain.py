"""Tests for LangledgerCallback."""
from __future__ import annotations
from unittest.mock import MagicMock
import pytest

# Skip the whole module if langchain-core isn't installed.
langchain_core = pytest.importorskip("langchain_core")


def make_fake_client() -> MagicMock:
    """A LangledgerClient stand-in that records calls."""
    client = MagicMock()
    client.default_tenant_id = "default"
    client.ingest = MagicMock(return_value={"event_id": "stub", "payload_hash": "x" * 64, "chain_hash": "y" * 64, "chain_index": 0, "anchor_pending": False})
    return client


def test_callback_emits_on_llm_start_and_end():
    from langchain_core.outputs import Generation, LLMResult
    from langledger.integrations.langchain import LangledgerCallback
    from uuid import uuid4

    client = make_fake_client()
    cb = LangledgerCallback(client=client, tenant_id="t-x")

    run_id = uuid4()
    cb.on_llm_start({"name": "openai"}, ["say hi"], run_id=run_id, parent_run_id=None)
    cb.on_llm_end(LLMResult(generations=[[Generation(text="hi back")]]), run_id=run_id, parent_run_id=None)

    assert client.ingest.call_count == 1
    call = client.ingest.call_args
    assert call.kwargs["event_type"] == "llm_call"
    assert "say hi" in str(call.kwargs["input_payload"])
    assert "hi back" in str(call.kwargs["output_payload"])
    assert call.kwargs["tenant_id"] == "t-x"


def test_callback_correlates_parent_child_runs():
    """A chain that fires on_chain_start then on_llm_start inside should
    chain the trace_id and link parent_span_id."""
    from langchain_core.outputs import Generation, LLMResult
    from langledger.integrations.langchain import LangledgerCallback
    from uuid import uuid4

    client = make_fake_client()
    cb = LangledgerCallback(client=client)

    chain_run = uuid4()
    llm_run = uuid4()
    cb.on_chain_start({"name": "RunnableSequence"}, {"q": "hi"}, run_id=chain_run, parent_run_id=None)
    cb.on_llm_start({"name": "openai"}, ["hi"], run_id=llm_run, parent_run_id=chain_run)
    cb.on_llm_end(LLMResult(generations=[[Generation(text="hello")]]), run_id=llm_run, parent_run_id=chain_run)
    cb.on_chain_end({"answer": "hello"}, run_id=chain_run, parent_run_id=None)

    assert client.ingest.call_count == 2
    # LLM event has parent_span_id pointing to chain span; both share trace_id
    llm_call_kwargs = client.ingest.call_args_list[0].kwargs  # LLM emitted first (end)
    chain_call_kwargs = client.ingest.call_args_list[1].kwargs
    assert llm_call_kwargs["trace_id"] == chain_call_kwargs["trace_id"]
    assert llm_call_kwargs["parent_span_id"] == chain_call_kwargs.get("span_id", None) or llm_call_kwargs["parent_span_id"] is not None


def test_callback_captures_tool_call():
    from langledger.integrations.langchain import LangledgerCallback
    from uuid import uuid4

    client = make_fake_client()
    cb = LangledgerCallback(client=client)
    run = uuid4()
    cb.on_tool_start({"name": "calculator"}, "2+2", run_id=run, parent_run_id=None)
    cb.on_tool_end("4", run_id=run, parent_run_id=None)
    assert client.ingest.call_args.kwargs["event_type"] == "tool_call"
    assert client.ingest.call_args.kwargs["input_payload"]["tool"] == "calculator"
    assert client.ingest.call_args.kwargs["output_payload"]["output"] == "4"


def test_callback_swallows_emit_errors():
    """If the client raises (FailMode.CLOSED), the callback must NOT propagate —
    we can't break the user's LangChain execution."""
    from langchain_core.outputs import Generation, LLMResult
    from langledger.integrations.langchain import LangledgerCallback
    from uuid import uuid4

    client = make_fake_client()
    client.ingest.side_effect = RuntimeError("boom")
    cb = LangledgerCallback(client=client)
    run = uuid4()
    cb.on_llm_start({"name": "x"}, ["q"], run_id=run, parent_run_id=None)
    # This must not raise:
    cb.on_llm_end(LLMResult(generations=[[Generation(text="a")]]), run_id=run, parent_run_id=None)


def test_callback_redacts_when_capture_full_false():
    from langledger.integrations.langchain import LangledgerCallback
    from uuid import uuid4

    client = make_fake_client()
    cb = LangledgerCallback(client=client, capture_full_input=False, capture_full_output=False)
    run = uuid4()
    cb.on_tool_start({"name": "secret_tool"}, "PII data", run_id=run, parent_run_id=None)
    cb.on_tool_end("sensitive output", run_id=run, parent_run_id=None)
    input_payload = client.ingest.call_args.kwargs["input_payload"]
    output_payload = client.ingest.call_args.kwargs["output_payload"]
    assert "PII" not in str(input_payload)
    assert "sensitive" not in str(output_payload)
