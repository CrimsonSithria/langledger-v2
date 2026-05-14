"""Tests for the claude-agent-sdk LangLedger integration."""
from __future__ import annotations
import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

# Skip the whole module if claude-agent-sdk isn't installed.
pytest.importorskip("claude_agent_sdk")


def make_fake_client() -> MagicMock:
    client = MagicMock()
    client.default_tenant_id = "default"
    _RECEIPT = {
        "event_id": "stub",
        "payload_hash": "x" * 64,
        "chain_hash": "y" * 64,
        "chain_index": 0,
        "anchor_pending": False,
    }
    client.ingest = MagicMock(return_value=_RECEIPT)
    # Hooks are async and the integration uses aingest to avoid blocking the
    # event loop. AsyncMock returns an awaitable that resolves to the receipt.
    client.aingest = AsyncMock(return_value=_RECEIPT)
    return client


def _run(coro):
    return asyncio.get_event_loop().run_until_complete(coro) if False else asyncio.run(coro)


def test_hook_emits_event_on_tool_use():
    """PreToolUse hook should emit a LangLedger event with event_type='tool_call'."""
    from langledger.integrations.claude_agent import LangledgerHook

    client = make_fake_client()
    hook = LangledgerHook(client, tenant_id="t-claude")

    input_data = {
        "session_id": "sess-1",
        "transcript_path": "/tmp/x",
        "cwd": "/tmp",
        "permission_mode": "default",
        "agent_id": "main",
        "agent_type": "agent",
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": "echo hi"},
        "tool_use_id": "tu-1",
    }
    result = _run(hook.pre_tool_use(input_data, "tu-1", {}))
    assert result == {}  # never alters agent flow

    assert client.aingest.call_count == 1
    kwargs = client.aingest.call_args.kwargs
    assert kwargs["event_type"] == "tool_call"
    assert kwargs["tenant_id"] == "t-claude"
    assert kwargs["input_payload"]["tool"] == "Bash"
    assert kwargs["input_payload"]["tool_input"]["command"] == "echo hi"
    assert kwargs["metadata"]["hook_event_name"] == "PreToolUse"
    assert kwargs["metadata"]["tool_use_id"] == "tu-1"


def test_hook_emits_event_on_post_tool_use_with_latency():
    """PostToolUse correlates with PreToolUse via tool_use_id and reports latency."""
    from langledger.integrations.claude_agent import LangledgerHook

    client = make_fake_client()
    hook = LangledgerHook(client, tenant_id="t-claude")

    pre = {
        "session_id": "sess-2",
        "hook_event_name": "PreToolUse",
        "tool_name": "Read",
        "tool_input": {"file_path": "/x"},
        "tool_use_id": "tu-2",
    }
    post = {
        "session_id": "sess-2",
        "hook_event_name": "PostToolUse",
        "tool_name": "Read",
        "tool_input": {"file_path": "/x"},
        "tool_response": "file contents",
        "tool_use_id": "tu-2",
    }
    _run(hook.pre_tool_use(pre, "tu-2", {}))
    _run(hook.post_tool_use(post, "tu-2", {}))

    assert client.aingest.call_count == 2
    pre_kwargs = client.aingest.call_args_list[0].kwargs
    post_kwargs = client.aingest.call_args_list[1].kwargs
    # Same trace
    assert pre_kwargs["trace_id"] == post_kwargs["trace_id"]
    # Post is parented to the pre span
    assert post_kwargs["parent_span_id"] == pre_kwargs["span_id"]
    # Latency is reported on the post event
    assert post_kwargs["latency_ms"] is not None
    assert post_kwargs["output_payload"]["tool_response"] == "file contents"


def test_hook_emits_event_on_user_prompt():
    """UserPromptSubmit hook produces event_type='llm_call' with prompt as input."""
    from langledger.integrations.claude_agent import LangledgerHook

    client = make_fake_client()
    hook = LangledgerHook(client, tenant_id="t-claude")

    input_data = {
        "session_id": "sess-3",
        "transcript_path": "/tmp/x",
        "cwd": "/tmp",
        "permission_mode": "default",
        "hook_event_name": "UserPromptSubmit",
        "prompt": "what is the weather",
    }
    _run(hook.user_prompt_submit(input_data, None, {}))

    assert client.aingest.call_count == 1
    kwargs = client.aingest.call_args.kwargs
    assert kwargs["event_type"] == "llm_call"
    assert kwargs["input_payload"]["prompt"] == "what is the weather"
    assert kwargs["metadata"]["hook_event_name"] == "UserPromptSubmit"


def test_hook_emits_agent_decision_on_stop():
    """Stop / agent events produce event_type='agent_decision'."""
    from langledger.integrations.claude_agent import LangledgerHook

    client = make_fake_client()
    hook = LangledgerHook(client)

    input_data = {
        "session_id": "sess-4",
        "transcript_path": "/tmp/x",
        "cwd": "/tmp",
        "permission_mode": "default",
        "hook_event_name": "Stop",
        "stop_hook_active": False,
    }
    _run(hook.agent_event(input_data, None, {}))

    assert client.aingest.call_count == 1
    kwargs = client.aingest.call_args.kwargs
    assert kwargs["event_type"] == "agent_decision"
    assert kwargs["metadata"]["hook_event_name"] == "Stop"


def test_session_correlates_trace_id_and_parent_spans():
    """All events in the same session_id share a trace_id and chain parent_span_ids."""
    from langledger.integrations.claude_agent import LangledgerHook

    client = make_fake_client()
    hook = LangledgerHook(client)

    sid = "sess-shared"
    _run(hook.user_prompt_submit(
        {"session_id": sid, "hook_event_name": "UserPromptSubmit", "prompt": "go"},
        None, {},
    ))
    _run(hook.pre_tool_use(
        {"session_id": sid, "hook_event_name": "PreToolUse", "tool_name": "Bash",
         "tool_input": {"command": "ls"}, "tool_use_id": "tu-A"},
        "tu-A", {},
    ))
    _run(hook.post_tool_use(
        {"session_id": sid, "hook_event_name": "PostToolUse", "tool_name": "Bash",
         "tool_input": {"command": "ls"}, "tool_response": "out", "tool_use_id": "tu-A"},
        "tu-A", {},
    ))

    assert client.aingest.call_count == 3
    trace_ids = {c.kwargs["trace_id"] for c in client.aingest.call_args_list}
    assert len(trace_ids) == 1, "All events in one session must share a trace_id"

    prompt = client.aingest.call_args_list[0].kwargs
    pre = client.aingest.call_args_list[1].kwargs
    post = client.aingest.call_args_list[2].kwargs
    # Prompt is root (no parent within session, since it's the first event)
    assert prompt["parent_span_id"] is None
    # Pre-tool-use is parented to prompt span
    assert pre["parent_span_id"] == prompt["span_id"]
    # Post-tool-use is parented to pre-tool-use span
    assert post["parent_span_id"] == pre["span_id"]


def test_wrap_options_merges_existing_hooks():
    """Existing user hooks must be preserved when wrap_options runs."""
    from claude_agent_sdk import ClaudeAgentOptions, HookMatcher
    from langledger.integrations.claude_agent import wrap_options

    async def user_hook(input_data, tool_use_id, context):
        return {}

    options = ClaudeAgentOptions(
        allowed_tools=["Bash"],
        hooks={
            "PreToolUse": [HookMatcher(matcher="Bash", hooks=[user_hook])],
        },
    )
    client = make_fake_client()
    wrapped = wrap_options(options, client, tenant_id="x")

    assert wrapped.hooks is not None
    pre = wrapped.hooks["PreToolUse"]
    # User's matcher is still present
    assert any(user_hook in m.hooks for m in pre)
    # Ours was appended
    assert len(pre) >= 2
    # And the other event types we register exist
    assert "PostToolUse" in wrapped.hooks
    assert "UserPromptSubmit" in wrapped.hooks


def test_wrap_options_no_existing_hooks():
    """wrap_options works when options has no prior hooks."""
    from claude_agent_sdk import ClaudeAgentOptions
    from langledger.integrations.claude_agent import wrap_options

    options = ClaudeAgentOptions(allowed_tools=["Bash"])
    client = make_fake_client()
    wrapped = wrap_options(options, client, tenant_id="x")
    assert wrapped.hooks is not None
    assert "PreToolUse" in wrapped.hooks
    assert "PostToolUse" in wrapped.hooks
    assert "UserPromptSubmit" in wrapped.hooks


def test_hook_swallows_emit_errors():
    """If LangledgerClient.aingest raises, the hook still returns {} and doesn't propagate."""
    from langledger.integrations.claude_agent import LangledgerHook

    client = MagicMock()
    client.default_tenant_id = "default"
    client.aingest = AsyncMock(side_effect=RuntimeError("ingester is down"))
    hook = LangledgerHook(client, tenant_id="t-x")

    result = _run(hook.pre_tool_use(
        {"session_id": "s", "hook_event_name": "PreToolUse", "tool_name": "Bash",
         "tool_input": {"command": "x"}, "tool_use_id": "tu-err"},
        "tu-err", {},
    ))
    assert result == {}

    result = _run(hook.user_prompt_submit(
        {"session_id": "s", "hook_event_name": "UserPromptSubmit", "prompt": "hi"},
        None, {},
    ))
    assert result == {}


def test_events_filter_restricts_attached_hooks():
    """Passing events=[...] only attaches those hooks."""
    from claude_agent_sdk import ClaudeAgentOptions
    from langledger.integrations.claude_agent import wrap_options

    options = ClaudeAgentOptions(allowed_tools=["Bash"])
    client = make_fake_client()
    wrapped = wrap_options(options, client, events=["PreToolUse"])
    assert wrapped.hooks is not None
    assert "PreToolUse" in wrapped.hooks
    assert "PostToolUse" not in wrapped.hooks
    assert "UserPromptSubmit" not in wrapped.hooks


def test_stop_evicts_session_state_no_memory_leak():
    """Long-running daemons accumulate sessions; Stop must evict our
    per-session state and sweep any stranded tool_use_ids."""
    from langledger.integrations.claude_agent import LangledgerHook

    client = make_fake_client()
    hook = LangledgerHook(client)
    sid = "sess-evict"

    _run(hook.user_prompt_submit(
        {"session_id": sid, "hook_event_name": "UserPromptSubmit", "prompt": "go"},
        None, {},
    ))
    _run(hook.pre_tool_use(
        {"session_id": sid, "hook_event_name": "PreToolUse", "tool_name": "Bash",
         "tool_input": {"command": "x"}, "tool_use_id": "tu-leak"},
        "tu-leak", {},
    ))
    # Simulate a cancelled tool call: PreToolUse fires but PostToolUse never does.
    # Then Stop fires.
    assert sid in hook._trace_by_session
    assert "tu-leak" in hook._open_tool_calls

    _run(hook.agent_event(
        {"session_id": sid, "hook_event_name": "Stop", "stop_hook_active": False},
        None, {},
    ))

    # All session state evicted, including the stranded tool call
    assert sid not in hook._trace_by_session
    assert sid not in hook._last_span_by_session
    assert "tu-leak" not in hook._open_tool_calls


def test_emit_uses_aingest_not_sync_ingest():
    """Hooks are async; using sync ingest would block the event loop. Verify
    aingest is called and sync ingest is not."""
    from langledger.integrations.claude_agent import LangledgerHook

    client = make_fake_client()
    hook = LangledgerHook(client)
    _run(hook.user_prompt_submit(
        {"session_id": "s-async", "hook_event_name": "UserPromptSubmit", "prompt": "hi"},
        None, {},
    ))
    assert client.aingest.call_count == 1
    assert client.ingest.call_count == 0  # MUST not block the event loop


def test_import_error_when_sdk_missing(monkeypatch):
    """If claude-agent-sdk isn't installed, helpful ImportError is raised."""
    import langledger.integrations.claude_agent as mod

    monkeypatch.setattr(mod, "_CLAUDE_AGENT_SDK_AVAILABLE", False)
    with pytest.raises(ImportError, match="langledger\\[anthropic\\]"):
        mod.LangledgerHook(MagicMock())
