"""OpenAI SDK integration for LangLedger.

Drop-in wrapper around openai.OpenAI() and openai.AsyncOpenAI() that audits
every chat.completions.create() call (sync + async) to LangLedger.

Scope today: chat.completions.create() (sync + async, non-streaming).
Not yet wrapped: responses.create(), streaming completions, embeddings,
images, files — all forwarded untouched. Tracked as v2.0.1 work.

Usage:
    from openai import OpenAI
    from langledger import LangledgerClient
    from langledger.integrations.openai import wrap

    ll = LangledgerClient(url="...", api_key="...")
    openai_client = wrap(OpenAI(), ll, tenant_id="my-tenant")
    # Now every call is audited:
    resp = openai_client.chat.completions.create(model="gpt-4", messages=[...])

Streaming responses are NOT yet audited (the first delta token wouldn't have
the full completion). Non-streaming calls work fully.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Any

try:
    import openai  # noqa: F401
    _OPENAI_AVAILABLE = True
except ImportError:
    _OPENAI_AVAILABLE = False

from ..client import LangledgerClient
from ..context import current_trace_id, new_span_id, new_trace_id

logger = logging.getLogger(__name__)


def _require_openai() -> None:
    if not _OPENAI_AVAILABLE:
        raise ImportError(
            "openai not installed. Install with `pip install langledger[openai]` "
            "or `pip install openai`."
        )


def _serialize_messages(messages: Any) -> list[dict]:
    """Convert OpenAI message list to JSON-safe dicts.

    Uses a small denylist of SDK-internal keys rather than an allowlist so
    that tool_calls / function_call / multimodal content blocks are preserved
    on assistant messages. Dropping tool_calls would silently lie about what
    the assistant actually said in tool-calling flows.
    """
    _drop = {"_request_id"}
    out: list[dict] = []
    for m in messages or []:
        if isinstance(m, dict):
            out.append({k: v for k, v in m.items() if k not in _drop})
        else:
            try:
                out.append(m.model_dump())
            except Exception:
                out.append({"_repr": repr(m)})
    return out


def _serialize_response(resp: Any) -> dict:
    """Extract the assistant message + usage from a ChatCompletion response."""
    out: dict[str, Any] = {}
    try:
        if hasattr(resp, "model_dump"):
            full = resp.model_dump()
        else:
            full = dict(resp)
        choices = full.get("choices") or []
        if choices:
            msg = choices[0].get("message", {})
            out["content"] = msg.get("content")
            tool_calls = msg.get("tool_calls")
            if tool_calls:
                out["tool_calls"] = tool_calls
        usage = full.get("usage")
        if usage:
            out["usage"] = usage
        out["finish_reason"] = (choices[0] or {}).get("finish_reason") if choices else None
        out["model"] = full.get("model")
        out["id"] = full.get("id")
    except Exception as e:
        out["_capture_error"] = str(e)
    return out


def _ingest_after(
    client: LangledgerClient,
    *,
    tenant_id: str | None,
    model: str | None,
    input_payload: dict,
    output_payload: dict,
    latency_ms: int,
    metadata: dict,
) -> None:
    """Best-effort ingest. Must never raise — wrapping OpenAI must be transparent."""
    try:
        client.ingest(
            trace_id=current_trace_id() or new_trace_id(),
            span_id=new_span_id(),
            event_type="llm_call",
            input_payload=input_payload,
            output_payload=output_payload,
            timestamp=datetime.now(timezone.utc),
            model_name=model,
            tenant_id=tenant_id,
            metadata=metadata,
            latency_ms=latency_ms,
        )
    except Exception as e:
        logger.warning("openai.wrap ingest failed: %s", e)


class _AuditedChatCompletions:
    """Proxy for openai_client.chat.completions that audits create()."""

    def __init__(
        self,
        inner: Any,
        ll_client: LangledgerClient,
        tenant_id: str | None,
        base_metadata: dict,
    ):
        self._inner = inner
        self._ll = ll_client
        self._tenant_id = tenant_id
        self._meta = dict(base_metadata)

    def create(self, *args, **kwargs):
        start = time.perf_counter()
        try:
            resp = self._inner.create(*args, **kwargs)
        except Exception as e:
            latency_ms = int((time.perf_counter() - start) * 1000)
            _ingest_after(
                self._ll,
                tenant_id=self._tenant_id,
                model=kwargs.get("model"),
                input_payload={"messages": _serialize_messages(kwargs.get("messages"))},
                output_payload={"_error": str(e), "_type": type(e).__name__},
                latency_ms=latency_ms,
                metadata={**self._meta, "openai_op": "chat.completions.create"},
            )
            raise
        latency_ms = int((time.perf_counter() - start) * 1000)
        stream = kwargs.get("stream", False)
        if not stream:
            _ingest_after(
                self._ll,
                tenant_id=self._tenant_id,
                model=kwargs.get("model"),
                input_payload={"messages": _serialize_messages(kwargs.get("messages"))},
                output_payload=_serialize_response(resp),
                latency_ms=latency_ms,
                metadata={**self._meta, "openai_op": "chat.completions.create"},
            )
        return resp

    def __getattr__(self, name: str) -> Any:
        # Forward anything else (e.g., .with_raw_response, .with_streaming_response)
        return getattr(self._inner, name)


class _AuditedAsyncChatCompletions:
    def __init__(
        self,
        inner: Any,
        ll_client: LangledgerClient,
        tenant_id: str | None,
        base_metadata: dict,
    ):
        self._inner = inner
        self._ll = ll_client
        self._tenant_id = tenant_id
        self._meta = dict(base_metadata)

    async def create(self, *args, **kwargs):
        start = time.perf_counter()
        try:
            resp = await self._inner.create(*args, **kwargs)
        except Exception as e:
            latency_ms = int((time.perf_counter() - start) * 1000)
            try:
                await self._ll.aingest(
                    trace_id=current_trace_id() or new_trace_id(),
                    span_id=new_span_id(),
                    event_type="llm_call",
                    input_payload={"messages": _serialize_messages(kwargs.get("messages"))},
                    output_payload={"_error": str(e), "_type": type(e).__name__},
                    timestamp=datetime.now(timezone.utc),
                    model_name=kwargs.get("model"),
                    tenant_id=self._tenant_id,
                    metadata={**self._meta, "openai_op": "chat.completions.create"},
                    latency_ms=latency_ms,
                )
            except Exception as ee:
                logger.warning("aingest after openai error failed: %s", ee)
            raise
        latency_ms = int((time.perf_counter() - start) * 1000)
        stream = kwargs.get("stream", False)
        if not stream:
            try:
                await self._ll.aingest(
                    trace_id=current_trace_id() or new_trace_id(),
                    span_id=new_span_id(),
                    event_type="llm_call",
                    input_payload={"messages": _serialize_messages(kwargs.get("messages"))},
                    output_payload=_serialize_response(resp),
                    timestamp=datetime.now(timezone.utc),
                    model_name=kwargs.get("model"),
                    tenant_id=self._tenant_id,
                    metadata={**self._meta, "openai_op": "chat.completions.create"},
                    latency_ms=latency_ms,
                )
            except Exception as e:
                logger.warning("aingest after openai succeeded but audit failed: %s", e)
        return resp

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class _ChatProxy:
    def __init__(
        self,
        inner: Any,
        ll: LangledgerClient,
        tenant_id: str | None,
        meta: dict,
        is_async: bool,
    ):
        self._inner = inner
        completions_cls = _AuditedAsyncChatCompletions if is_async else _AuditedChatCompletions
        self.completions = completions_cls(inner.completions, ll, tenant_id, meta)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class _LangledgerOpenAIWrapper:
    """Lightweight wrapper around an openai.OpenAI / openai.AsyncOpenAI instance.

    Intercepts .chat.completions.create() (and a-create) for auditing; forwards
    everything else (.embeddings, .images, .files, etc.) untouched.
    """

    def __init__(
        self,
        inner: Any,
        ll: LangledgerClient,
        tenant_id: str | None,
        metadata: dict,
        is_async: bool,
    ):
        self._inner = inner
        self._is_async = is_async
        self.chat = _ChatProxy(inner.chat, ll, tenant_id, metadata, is_async=is_async)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def wrap(
    openai_client: Any,
    langledger_client: LangledgerClient,
    *,
    tenant_id: str | None = None,
    metadata: dict | None = None,
) -> Any:
    """Wrap an openai.OpenAI() or openai.AsyncOpenAI() instance so that every
    chat.completions.create() call is audited to LangLedger.

    Detects sync vs async automatically by checking the class name.
    """
    _require_openai()
    cls_name = openai_client.__class__.__name__
    is_async = cls_name.startswith("Async") or "Async" in cls_name
    return _LangledgerOpenAIWrapper(
        openai_client, langledger_client,
        tenant_id=tenant_id, metadata=dict(metadata or {}),
        is_async=is_async,
    )
