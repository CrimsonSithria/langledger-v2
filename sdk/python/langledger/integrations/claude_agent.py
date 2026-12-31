"""Anthropic Claude Agent SDK integration for LangLedger.

Wires LangLedger event ingestion into the `claude-agent-sdk` hook system.
Each fired hook (PreToolUse, PostToolUse, UserPromptSubmit, Stop, etc.) is
translated into a LangLedger event and forwarded to the configured
LangledgerClient.

Event-type mapping:
    UserPromptSubmit  -> llm_call         (prompt is the input)
    PreToolUse        -> tool_call        (tool invocation, input only)
    PostToolUse       -> tool_call        (tool invocation, with response)
    Stop / SubagentStop / agent message -> agent_decision

Usage:
    from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient
    from langledger import LangledgerClient
    from langledger.integrations.claude_agent import wrap_options

    ll = LangledgerClient(url="...", api_key="...")
    options = ClaudeAgentOptions(allowed_tools=["Bash", "Read"])
    options = wrap_options(options, ll, tenant_id="my-tenant")

    async with ClaudeSDKClient(options=options) as client:
        await client.query("hello")

Hooks are non-intrusive: they always return an empty dict so the agent
behaves identically. Emit errors are swallowed; the hook never breaks the
agent loop.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Any

try:
    from claude_agent_sdk import ClaudeAgentOptions, HookMatcher
    _CLAUDE_AGENT_SDK_AVAILABLE = True
except ImportError:
    _CLAUDE_AGENT_SDK_AVAILABLE = False
    ClaudeAgentOptions = None  # type: ignore[assignment,misc]
    HookMatcher = None  # type: ignore[assignment,misc]

from ..client import LangledgerClient
from ..context import new_span_id, new_trace_id

logger = logging.getLogger(__name__)


# Hook event names the SDK exposes.
_TOOL_EVENTS = {"PreToolUse", "PostToolUse", "PostToolUseFailure"}
_PROMPT_EVENTS = {"UserPromptSubmit"}
_AGENT_EVENTS = {"Stop", "SubagentStop", "SubagentStart", "Notification"}
ALL_HOOK_EVENTS = _TOOL_EVENTS | _PROMPT_EVENTS | _AGENT_EVENTS | {"PreCompact"}


def _require_sdk() -> None:
    if not _CLAUDE_AGENT_SDK_AVAILABLE:
        raise ImportError(
            "claude-agent-sdk not installed. Install with "
            "`pip install langledger[anthropic]` or `pip install claude-agent-sdk`."
        )


def _event_type_for(hook_event_name: str) -> str:
    if hook_event_name in _TOOL_EVENTS:
        return "tool_call"
    if hook_event_name in _PROMPT_EVENTS:
        return "llm_call"
    return "agent_decision"


class LangledgerHook:
    """Factory + state holder for LangLedger hook callables.

    Each session (keyed by session_id from the hook input) gets a stable
    trace_id and a chain of span_ids so PreToolUse/PostToolUse for the
    same tool_use_id can be correlated.

    Public methods are async callables matching the claude-agent-sdk hook
    signature: `(input_data, tool_use_id, context) -> dict`.
    """

    def __init__(
        self,
        client: LangledgerClient,
        *,
        tenant_id: str | None = None,
        capture_full_input: bool = True,
        capture_full_output: bool = True,
        metadata: dict[str, Any] | None = None,
        event_type_override: dict[str, str] | None = None,
    ):
        _require_sdk()
        self.client = client
        self.tenant_id = tenant_id
        self.capture_full_input = capture_full_input
        self.capture_full_output = capture_full_output
        self.base_metadata = dict(metadata or {})
        self.event_type_override = dict(event_type_override or {})
        # session_id -> trace_id
        self._trace_by_session: dict[str, str] = {}
        # tool_use_id -> dict with span_id, parent_span_id, input_payload, start_time
        self._open_tool_calls: dict[str, dict[str, Any]] = {}
        # session_id -> last span_id (used as parent for new spans in same session)
        self._last_span_by_session: dict[str, str] = {}

    # --------- trace/span bookkeeping ---------

    def _trace_for_session(self, session_id: str | None) -> str:
        key = session_id or "_default"
        tid = self._trace_by_session.get(key)
        if tid is None:
            tid = new_trace_id()
            self._trace_by_session[key] = tid
        return tid

    def _parent_span(self, session_id: str | None) -> str | None:
        key = session_id or "_default"
        return self._last_span_by_session.get(key)

    def _set_last_span(self, session_id: str | None, span_id: str) -> None:
        key = session_id or "_default"
        self._last_span_by_session[key] = span_id

    # --------- emit ---------

    async def _emit(
        self,
        *,
        event_type: str,
        trace_id: str,
        span_id: str,
        parent_span_id: str | None,
        input_payload: dict,
        output_payload: dict,
        latency_ms: int | None = None,
        extra_metadata: dict | None = None,
    ) -> None:
        meta = dict(self.base_metadata)
        if extra_metadata:
            meta.update(extra_metadata)
        et = self.event_type_override.get(event_type, event_type)
        try:
            # Hooks are async — must use aingest, otherwise sync httpx blocks
            # the asyncio event loop for every hook event (tens to hundreds
            # of ms each), stalling the entire agent's I/O.
            await self.client.aingest(
                trace_id=trace_id,
                span_id=span_id,
                parent_span_id=parent_span_id,
                event_type=et,
                input_payload=input_payload,
                output_payload=output_payload,
                timestamp=datetime.now(timezone.utc),
                tenant_id=self.tenant_id,
                metadata=meta,
                latency_ms=latency_ms,
            )
        except Exception as e:
            # Defense in depth — never break the agent loop.
            logger.warning("LangledgerHook emit failed: %s", e)

    # --------- hook callables (async, matching SDK signature) ---------

    async def pre_tool_use(
        self,
        input_data: dict,
        tool_use_id: str | None,
        context: Any,
    ) -> dict:
        try:
            session_id = input_data.get("session_id")
            trace_id = self._trace_for_session(session_id)
            parent_span_id = self._parent_span(session_id)
            span_id = new_span_id()
            tool_name = input_data.get("tool_name", "unknown")
            tool_input = (
                input_data.get("tool_input", {})
                if self.capture_full_input
                else {"_redacted": True}
            )

            input_payload = {"tool": tool_name, "tool_input": tool_input}
            # Stash so PostToolUse can correlate + compute latency.
            if tool_use_id:
                self._open_tool_calls[tool_use_id] = {
                    "trace_id": trace_id,
                    "span_id": span_id,
                    "parent_span_id": parent_span_id,
                    "start_time": time.perf_counter(),
                    "input_payload": input_payload,
                    "session_id": session_id,
                }
            self._set_last_span(session_id, span_id)
            # Emit a pre-event so the call is durably recorded even if the
            # agent crashes before PostToolUse fires.
            await self._emit(
                event_type="tool_call",
                trace_id=trace_id,
                span_id=span_id,
                parent_span_id=parent_span_id,
                input_payload=input_payload,
                output_payload={"_phase": "pre"},
                extra_metadata={
                    "hook_event_name": "PreToolUse",
                    "tool_use_id": tool_use_id,
                    "session_id": session_id,
                },
            )
        except Exception as e:
            logger.warning("pre_tool_use hook failure: %s", e)
        return {}

    async def post_tool_use(
        self,
        input_data: dict,
        tool_use_id: str | None,
        context: Any,
    ) -> dict:
        try:
            session_id = input_data.get("session_id")
            tool_name = input_data.get("tool_name", "unknown")
            tool_response = (
                input_data.get("tool_response") if self.capture_full_output else "[redacted]"
            )
            hook_event_name = input_data.get("hook_event_name", "PostToolUse")

            open_call = self._open_tool_calls.pop(tool_use_id, None) if tool_use_id else None
            if open_call:
                trace_id = open_call["trace_id"]
                # Use a fresh span for the post-event, parented to the pre-event span.
                parent_span_id = open_call["span_id"]
                latency_ms = int((time.perf_counter() - open_call["start_time"]) * 1000)
                input_payload = open_call["input_payload"]
            else:
                trace_id = self._trace_for_session(session_id)
                parent_span_id = self._parent_span(session_id)
                latency_ms = None
                tool_input = (
                    input_data.get("tool_input", {})
                    if self.capture_full_input
                    else {"_redacted": True}
                )
                input_payload = {"tool": tool_name, "tool_input": tool_input}
            span_id = new_span_id()
            self._set_last_span(session_id, span_id)

            output_payload: dict[str, Any] = {"_phase": "post", "tool_response": tool_response}
            await self._emit(
                event_type="tool_call",
                trace_id=trace_id,
                span_id=span_id,
                parent_span_id=parent_span_id,
                input_payload=input_payload,
                output_payload=output_payload,
                latency_ms=latency_ms,
                extra_metadata={
                    "hook_event_name": hook_event_name,
                    "tool_use_id": tool_use_id,
                    "session_id": session_id,
                },
            )
        except Exception as e:
            logger.warning("post_tool_use hook failure: %s", e)
        return {}

    async def user_prompt_submit(
        self,
        input_data: dict,
        tool_use_id: str | None,
        context: Any,
    ) -> dict:
        try:
            session_id = input_data.get("session_id")
            trace_id = self._trace_for_session(session_id)
            parent_span_id = self._parent_span(session_id)
            span_id = new_span_id()
            self._set_last_span(session_id, span_id)
            prompt = input_data.get("prompt", "")
            input_payload = (
                {"prompt": prompt} if self.capture_full_input else {"prompt_len": len(prompt)}
            )
            await self._emit(
                event_type="llm_call",
                trace_id=trace_id,
                span_id=span_id,
                parent_span_id=parent_span_id,
                input_payload=input_payload,
                output_payload={},
                extra_metadata={
                    "hook_event_name": "UserPromptSubmit",
                    "session_id": session_id,
                },
            )
        except Exception as e:
            logger.warning("user_prompt_submit hook failure: %s", e)
        return {}

    async def agent_event(
        self,
        input_data: dict,
        tool_use_id: str | None,
        context: Any,
    ) -> dict:
        """Generic catch-all for Stop / SubagentStop / SubagentStart / Notification / PreCompact."""
        try:
            session_id = input_data.get("session_id")
            hook_event_name = input_data.get("hook_event_name", "agent_event")
            trace_id = self._trace_for_session(session_id)
            parent_span_id = self._parent_span(session_id)
            span_id = new_span_id()
            self._set_last_span(session_id, span_id)
            # Strip noisy fields, keep the interesting ones.
            payload = {
                k: v for k, v in input_data.items()
                if k not in {"transcript_path", "cwd"}
            }
            await self._emit(
                event_type="agent_decision",
                trace_id=trace_id,
                span_id=span_id,
                parent_span_id=parent_span_id,
                input_payload={"hook_event_name": hook_event_name},
                output_payload=payload,
                extra_metadata={
                    "hook_event_name": hook_event_name,
                    "session_id": session_id,
                },
            )
            # Evict per-session state on terminal events so long-lived
            # daemons (running many sessions) don't accumulate unbounded
            # entries in our internal dicts.
            if hook_event_name in {"Stop", "SubagentStop"}:
                key = session_id or "_default"
                self._trace_by_session.pop(key, None)
                self._last_span_by_session.pop(key, None)
                # Sweep any stranded tool calls for this session (cancelled
                # mid-execution, timeout, crash).
                stranded = [
                    tid for tid, v in self._open_tool_calls.items()
                    if v.get("session_id") == session_id
                ]
                for tid in stranded:
                    self._open_tool_calls.pop(tid, None)
        except Exception as e:
            logger.warning("agent_event hook failure: %s", e)
        return {}

    # --------- expose as hook-dict for ClaudeAgentOptions ---------

    def as_hooks_dict(self) -> dict:
        """Return a dict suitable for `ClaudeAgentOptions(hooks=...)`."""
        _require_sdk()
        return {
            "PreToolUse": [HookMatcher(matcher=None, hooks=[self.pre_tool_use])],
            "PostToolUse": [HookMatcher(matcher=None, hooks=[self.post_tool_use])],
            "PostToolUseFailure": [HookMatcher(matcher=None, hooks=[self.post_tool_use])],
            "UserPromptSubmit": [HookMatcher(matcher=None, hooks=[self.user_prompt_submit])],
            "Stop": [HookMatcher(matcher=None, hooks=[self.agent_event])],
            "SubagentStop": [HookMatcher(matcher=None, hooks=[self.agent_event])],
            "SubagentStart": [HookMatcher(matcher=None, hooks=[self.agent_event])],
            "Notification": [HookMatcher(matcher=None, hooks=[self.agent_event])],
            "PreCompact": [HookMatcher(matcher=None, hooks=[self.agent_event])],
        }


def wrap_options(
    options: Any,
    client: LangledgerClient,
    *,
    tenant_id: str | None = None,
    capture_full_input: bool = True,
    capture_full_output: bool = True,
    metadata: dict[str, Any] | None = None,
    event_type_override: dict[str, str] | None = None,
    events: list[str] | None = None,
) -> Any:
    """Merge LangLedger hooks into a `ClaudeAgentOptions` instance.

    Existing hooks in `options.hooks` are preserved — ours are *appended*
    to each event's HookMatcher list, never replacing the user's.

    Args:
        options: a `ClaudeAgentOptions` instance (or dict for advanced use).
        client: configured LangledgerClient.
        tenant_id: forwarded to every emitted event.
        events: optionally restrict which hook events we attach to.
            Defaults to all supported events.

    Returns the same options object, mutated.
    """
    _require_sdk()
    hook = LangledgerHook(
        client,
        tenant_id=tenant_id,
        capture_full_input=capture_full_input,
        capture_full_output=capture_full_output,
        metadata=metadata,
        event_type_override=event_type_override,
    )
    new_hooks = hook.as_hooks_dict()
    if events is not None:
        new_hooks = {k: v for k, v in new_hooks.items() if k in set(events)}

    # `options` may be a dataclass (ClaudeAgentOptions) or a dict.
    if isinstance(options, dict):
        existing = options.get("hooks") or {}
        merged = _merge_hooks(existing, new_hooks)
        options["hooks"] = merged
        # Stash hook on options so callers can introspect / unit-test it.
        options.setdefault("_langledger_hook", hook)
        return options

    existing = getattr(options, "hooks", None) or {}
    merged = _merge_hooks(existing, new_hooks)
    try:
        options.hooks = merged
    except (AttributeError, TypeError):
        # Frozen dataclass — fall back to dataclasses.replace.
        import dataclasses
        options = dataclasses.replace(options, hooks=merged)
    # Stash for introspection.
    try:
        object.__setattr__(options, "_langledger_hook", hook)
    except Exception:
        pass
    return options


def _merge_hooks(existing: dict, new: dict) -> dict:
    """Append new HookMatchers to existing per-event lists."""
    merged: dict = {k: list(v) for k, v in (existing or {}).items()}
    for event_name, matchers in new.items():
        merged.setdefault(event_name, [])
        merged[event_name].extend(matchers)
    return merged
