"""LangChain / LangGraph integration for LangLedger.

Drop-in `BaseCallbackHandler` subclass that emits a LangLedger event for
every LLM call, tool call, chain run, and agent action. Works with both
LangChain (chains, agents) and LangGraph (nodes, edges).

Usage:
    from langchain_openai import ChatOpenAI
    from langledger import LangledgerClient
    from langledger.integrations.langchain import LangledgerCallback

    client = LangledgerClient(url="...", api_key="...")
    cb = LangledgerCallback(client=client, tenant_id="my-tenant")

    llm = ChatOpenAI(callbacks=[cb])
    # or for a graph:
    # graph.invoke({"input": "..."}, config={"callbacks": [cb]})

The callback uses LangChain's run_id (UUID) to correlate start/end events,
so a single LLM call produces one LangLedger event with both prompt and
completion captured.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

try:
    from langchain_core.callbacks import BaseCallbackHandler

    _LANGCHAIN_AVAILABLE = True
except ImportError:
    _LANGCHAIN_AVAILABLE = False
    BaseCallbackHandler = object  # type: ignore[assignment,misc]

from ..client import LangledgerClient
from ..context import new_span_id, new_trace_id

logger = logging.getLogger(__name__)


def _require_langchain() -> None:
    if not _LANGCHAIN_AVAILABLE:
        raise ImportError(
            "langchain-core not installed. Install with `pip install langledger[langchain]` "
            "or `pip install langchain-core`."
        )


class LangledgerCallback(BaseCallbackHandler):  # type: ignore[misc]
    """LangChain callback that audits LLM/tool/chain/agent events to LangLedger.

    Constructor args:
        client: a configured LangledgerClient
        tenant_id: tenant to scope events to (default: client.default_tenant_id)
        capture_full_input: include the full prompt/messages in input_payload (default True)
        capture_full_output: include the full completion in output_payload (default True)
        metadata: dict merged into every event's metadata field
        event_type_override: dict to remap LangChain event names to LangLedger event_types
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
        _require_langchain()
        super().__init__()
        self.client = client
        self.tenant_id = tenant_id
        self.capture_full_input = capture_full_input
        self.capture_full_output = capture_full_output
        self.base_metadata = dict(metadata or {})
        self.event_type_override = dict(event_type_override or {})
        # Maps LangChain run_id -> dict with: trace_id, span_id, parent_span_id,
        # start_time, captured input. Filled on *_start, drained on *_end.
        self._runs: dict[UUID, dict[str, Any]] = {}
        # Map from run UUID -> our internal LangLedger span_id (16 hex chars).
        # Re-used so parent_run_id can be resolved to the right span.
        self._span_by_run: dict[UUID, str] = {}
        # The first run we see seeds the trace_id; subsequent runs in the same
        # request inherit it via parent_run_id chaining.
        self._trace_by_root: dict[UUID, str] = {}

    # --------- helpers ---------

    def _resolve_trace_span(
        self,
        run_id: UUID,
        parent_run_id: UUID | None,
    ) -> tuple[str, str, str | None]:
        """Return (trace_id, span_id, parent_span_id) for this run."""
        # Find the trace_id by walking up to the root run
        if parent_run_id is None:
            trace_id = new_trace_id()
            self._trace_by_root[run_id] = trace_id
            parent_span_id = None
        else:
            # Inherit from parent run's trace
            parent_span_id = self._span_by_run.get(parent_run_id)
            # Find root: parent_run_id should already have a trace_id mapped via its own ancestry
            trace_id = self._find_trace_id(parent_run_id) or new_trace_id()
            # If we minted a fresh trace_id for an orphan, record it
            if parent_run_id not in self._trace_by_root and run_id not in self._trace_by_root:
                self._trace_by_root[run_id] = trace_id
        span_id = new_span_id()
        self._span_by_run[run_id] = span_id
        return trace_id, span_id, parent_span_id

    def _find_trace_id(self, run_id: UUID) -> str | None:
        """Walk the parent chain to find a trace_id. The root run holds it."""
        if run_id in self._trace_by_root:
            return self._trace_by_root[run_id]
        # If we don't have it, the run isn't a known root — caller should fall back
        return None

    def _emit(
        self,
        event_type: str,
        run_id: UUID,
        parent_run_id: UUID | None,
        input_payload: dict,
        output_payload: dict,
        *,
        model_name: str | None = None,
        latency_ms: int | None = None,
        extra_metadata: dict | None = None,
    ) -> None:
        run_info = self._runs.pop(run_id, None)
        # Drain the per-run state to prevent monotonic memory growth in
        # long-running agent loops (LangGraph servers, persistent agents).
        # Safe to delete: children that needed our span_id captured it during
        # their own _start, before we drain here.
        self._span_by_run.pop(run_id, None)
        self._trace_by_root.pop(run_id, None)
        if run_info is None:
            # *_end without prior *_start, or recursion mismatch — synthesize trace
            trace_id, span_id, parent_span_id = self._resolve_trace_span(run_id, parent_run_id)
        else:
            trace_id = run_info["trace_id"]
            span_id = run_info["span_id"]
            parent_span_id = run_info.get("parent_span_id")
            if latency_ms is None and "start_time" in run_info:
                latency_ms = int((time.perf_counter() - run_info["start_time"]) * 1000)
        meta = dict(self.base_metadata)
        meta["langchain_run_id"] = str(run_id)
        if parent_run_id is not None:
            meta["langchain_parent_run_id"] = str(parent_run_id)
        if extra_metadata:
            meta.update(extra_metadata)
        et = self.event_type_override.get(event_type, event_type)
        try:
            self.client.ingest(
                trace_id=trace_id,
                span_id=span_id,
                parent_span_id=parent_span_id,
                event_type=et,
                input_payload=input_payload,
                output_payload=output_payload,
                timestamp=datetime.now(timezone.utc),
                model_name=model_name,
                tenant_id=self.tenant_id,
                metadata=meta,
                latency_ms=latency_ms,
            )
        except Exception as e:
            # Defense in depth — client should already swallow under FailMode.OPEN,
            # but if user has FailMode.CLOSED we must not break LangChain execution.
            logger.warning("LangledgerCallback emit failed: %s", e)

    def _start(
        self,
        run_id: UUID,
        parent_run_id: UUID | None,
        captured_input: dict,
    ) -> None:
        trace_id, span_id, parent_span_id = self._resolve_trace_span(run_id, parent_run_id)
        self._runs[run_id] = {
            "trace_id": trace_id,
            "span_id": span_id,
            "parent_span_id": parent_span_id,
            "start_time": time.perf_counter(),
            "input": captured_input,
        }

    # --------- LangChain hooks ---------

    def on_llm_start(
        self,
        serialized: dict[str, Any],
        prompts: list[str],
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> None:
        input_payload = (
            {"prompts": prompts} if self.capture_full_input else {"prompt_count": len(prompts)}
        )
        self._start(run_id, parent_run_id, input_payload)

    def on_chat_model_start(
        self,
        serialized: dict[str, Any],
        messages: list[list[Any]],  # list of list of BaseMessage
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> None:
        if self.capture_full_input:
            input_payload = {
                "messages": [
                    [
                        {
                            "type": getattr(m, "type", type(m).__name__),
                            "content": getattr(m, "content", str(m)),
                        }
                        for m in batch
                    ]
                    for batch in messages
                ],
            }
        else:
            input_payload = {"message_batches": len(messages)}
        self._start(run_id, parent_run_id, input_payload)

    def on_llm_end(
        self,
        response: Any,  # LLMResult
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> None:
        try:
            output_text = []
            for gen_list in getattr(response, "generations", []):
                for gen in gen_list:
                    output_text.append(getattr(gen, "text", "") or str(getattr(gen, "message", "")))
            if self.capture_full_output:
                output_payload = {"completions": output_text}
            else:
                output_payload = {"completion_count": len(output_text)}
            usage = (getattr(response, "llm_output", None) or {}).get("token_usage", {})
            if usage:
                output_payload["token_usage"] = usage
            model_name = (getattr(response, "llm_output", None) or {}).get("model_name")
        except Exception as e:
            output_payload = {"_error_capturing_output": str(e)}
            model_name = None
        self._emit(
            "llm_call",
            run_id,
            parent_run_id,
            self._runs.get(run_id, {}).get("input", {}),
            output_payload,
            model_name=model_name,
        )

    def on_llm_error(
        self,
        error: BaseException,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> None:
        output_payload = {"_error": str(error), "_type": type(error).__name__}
        self._emit(
            "llm_call",
            run_id,
            parent_run_id,
            self._runs.get(run_id, {}).get("input", {}),
            output_payload,
        )

    def on_tool_start(
        self,
        serialized: dict[str, Any],
        input_str: str,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> None:
        tool_name = (serialized or {}).get("name") or "unknown_tool"
        input_payload = {
            "tool": tool_name,
            "input": input_str if self.capture_full_input else "[redacted]",
        }
        self._start(run_id, parent_run_id, input_payload)

    def on_tool_end(
        self,
        output: str,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> None:
        output_payload = {"output": output if self.capture_full_output else "[redacted]"}
        self._emit(
            "tool_call",
            run_id,
            parent_run_id,
            self._runs.get(run_id, {}).get("input", {}),
            output_payload,
        )

    def on_tool_error(
        self,
        error: BaseException,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> None:
        output_payload = {"_error": str(error), "_type": type(error).__name__}
        self._emit(
            "tool_call",
            run_id,
            parent_run_id,
            self._runs.get(run_id, {}).get("input", {}),
            output_payload,
        )

    def on_chain_start(
        self,
        serialized: dict[str, Any],
        inputs: dict[str, Any],
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> None:
        chain_name = (serialized or {}).get("name") or (serialized or {}).get("id", ["unknown"])[-1]
        # Chains can have nested children (LangGraph nodes especially). Only emit
        # the top-level chain by default to keep the audit trail readable.
        input_payload = {
            "chain": str(chain_name),
            "inputs": inputs if self.capture_full_input else None,
        }
        self._start(run_id, parent_run_id, input_payload)

    def on_chain_end(
        self,
        outputs: dict[str, Any],
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> None:
        output_payload = {"outputs": outputs if self.capture_full_output else None}
        self._emit(
            "agent_decision",
            run_id,
            parent_run_id,
            self._runs.get(run_id, {}).get("input", {}),
            output_payload,
        )

    def on_chain_error(
        self,
        error: BaseException,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> None:
        output_payload = {"_error": str(error), "_type": type(error).__name__}
        self._emit(
            "agent_decision",
            run_id,
            parent_run_id,
            self._runs.get(run_id, {}).get("input", {}),
            output_payload,
        )

    def on_agent_action(
        self,
        action: Any,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> None:
        # Agent decisions are part of a larger chain run — emit a quick decision marker
        agent_log = getattr(action, "log", None)
        meta = {
            "agent_tool": getattr(action, "tool", None),
            "agent_log": agent_log[:200] if agent_log else None,
        }
        try:
            self.client.ingest(
                trace_id=self._find_trace_id(parent_run_id or run_id) or new_trace_id(),
                span_id=new_span_id(),
                event_type="agent_decision",
                input_payload={"tool_input": getattr(action, "tool_input", None)},
                output_payload={},
                tenant_id=self.tenant_id,
                metadata={**self.base_metadata, **meta, "langchain_run_id": str(run_id)},
            )
        except Exception as e:
            logger.warning("on_agent_action emit failed: %s", e)
