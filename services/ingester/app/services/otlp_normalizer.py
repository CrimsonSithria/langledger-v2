"""OTLP span → CanonicalEvent normalizer.

Maps OpenTelemetry GenAI semantic conventions to LangLedger's event model.
References:
  https://opentelemetry.io/docs/specs/semconv/gen-ai/
"""
from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from ..models.event import CanonicalEvent, EventType

logger = logging.getLogger(__name__)


def _any_value(val: Any) -> Any:
    """Unpack a single OTLP AnyValue. Returns None for unsupported variants."""
    if val.HasField("string_value"):
        return val.string_value
    if val.HasField("int_value"):
        return val.int_value
    if val.HasField("double_value"):
        return val.double_value
    if val.HasField("bool_value"):
        return val.bool_value
    if val.HasField("array_value"):
        return [_any_value(v) for v in val.array_value.values]
    return None


def _attr_dict(attrs: list[Any] | None) -> dict[str, Any]:
    """Convert OTLP KeyValue list to a flat dict. Handles all AnyValue variants."""
    out: dict[str, Any] = {}
    if attrs is None:
        return out
    for kv in attrs:
        key = kv.key
        val = kv.value
        if val.HasField("string_value"):
            out[key] = val.string_value
        elif val.HasField("int_value"):
            out[key] = val.int_value
        elif val.HasField("double_value"):
            out[key] = val.double_value
        elif val.HasField("bool_value"):
            out[key] = val.bool_value
        elif val.HasField("array_value"):
            out[key] = [_any_value(v) for v in val.array_value.values]
        else:
            logger.warning("OTLP attribute %r has unsupported AnyValue type, skipping", key)
    return out


def _hex(b: bytes) -> str:
    return b.hex()


def _ns_to_dt(ns: int) -> datetime:
    """Convert OTLP nanoseconds-since-epoch to UTC datetime."""
    return datetime.fromtimestamp(ns / 1e9, tz=UTC)


def _classify_event_type(attrs: dict[str, Any], span_name: str) -> EventType:
    """Best-effort mapping of OTLP span to LangLedger EventType."""
    # OpenTelemetry GenAI convention: gen_ai.system, gen_ai.operation.name
    op = attrs.get("gen_ai.operation.name") or attrs.get("llm.request.type")
    if op in ("chat", "completion", "text_completion"):
        return EventType.LLM_CALL
    if op == "embedding" or "embedding" in span_name.lower():
        return EventType.EMBEDDING
    if "tool" in span_name.lower() or attrs.get("tool.name"):
        return EventType.TOOL_CALL
    if "retrieval" in span_name.lower() or attrs.get("retrieval.query"):
        return EventType.RETRIEVAL
    # default: agent decision
    return EventType.AGENT_DECISION


def normalize_span(span: Any, resource_attrs: dict[str, Any]) -> CanonicalEvent | None:
    """Convert one OTLP Span proto to a CanonicalEvent. Returns None if span is unusable."""
    try:
        span_attrs = _attr_dict(span.attributes)
        merged_attrs = {**resource_attrs, **span_attrs}

        trace_id_hex = _hex(span.trace_id) if span.trace_id else None
        span_id_hex = _hex(span.span_id) if span.span_id else None
        parent_span_id_hex = _hex(span.parent_span_id) if span.parent_span_id else None

        if not trace_id_hex or not span_id_hex:
            logger.warning("OTLP span missing trace_id or span_id, skipping")
            return None

        # Extract input/output from GenAI conventions
        input_payload: dict[str, Any] = {}
        output_payload: dict[str, Any] = {}
        if "gen_ai.prompt" in merged_attrs:
            input_payload["prompt"] = merged_attrs["gen_ai.prompt"]
        if "gen_ai.completion" in merged_attrs:
            output_payload["completion"] = merged_attrs["gen_ai.completion"]
        if "gen_ai.usage.input_tokens" in merged_attrs:
            input_payload["input_tokens"] = merged_attrs["gen_ai.usage.input_tokens"]
        if "gen_ai.usage.output_tokens" in merged_attrs:
            output_payload["output_tokens"] = merged_attrs["gen_ai.usage.output_tokens"]

        model_name = merged_attrs.get("gen_ai.request.model") or merged_attrs.get(
            "llm.request.model"
        )

        latency_ms = None
        if span.end_time_unix_nano and span.start_time_unix_nano:
            latency_ms = int((span.end_time_unix_nano - span.start_time_unix_nano) / 1_000_000)

        return CanonicalEvent(
            event_id=uuid4(),
            trace_id=trace_id_hex,
            span_id=span_id_hex,
            parent_span_id=parent_span_id_hex,
            event_type=_classify_event_type(merged_attrs, span.name),
            timestamp=(
                _ns_to_dt(span.start_time_unix_nano)
                if span.start_time_unix_nano
                else datetime.now(UTC)
            ),
            model_name=model_name,
            tenant_id=resource_attrs.get("tenant.id", "default"),
            input_payload=input_payload,
            output_payload=output_payload,
            metadata={
                k: v
                for k, v in merged_attrs.items()
                if k.startswith(("gen_ai.", "llm.", "agent."))
            },
            cost_usd=None,
            latency_ms=latency_ms,
        )
    except Exception as e:
        logger.exception("OTLP normalize failed: %s", e)
        return None
