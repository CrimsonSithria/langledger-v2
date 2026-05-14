from __future__ import annotations

from datetime import datetime, timezone, timedelta
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from services.ingester.app.models.event import CanonicalEvent, EventType
from services.ingester.app.models.verification import (
    LayerResult,
    VerificationResult,
)


def _valid_kwargs() -> dict:
    return {
        "trace_id": "trace-a",
        "span_id": "span-a",
        "event_type": EventType.LLM_CALL,
        "timestamp": datetime(2026, 5, 15, 12, 0, 0, tzinfo=timezone.utc),
        "model_name": "test-model",
        "input_payload": {"q": "hi"},
        "output_payload": {"a": "hello"},
        "metadata": {},
    }


def test_canonical_event_valid():
    ev = CanonicalEvent(**_valid_kwargs())
    assert ev.trace_id == "trace-a"
    assert ev.event_type == EventType.LLM_CALL
    assert ev.tenant_id == "default"
    assert ev.timestamp.tzinfo is not None


def test_canonical_event_frozen():
    ev = CanonicalEvent(**_valid_kwargs())
    with pytest.raises(ValidationError):
        ev.input_payload = {"x": 1}


def test_canonical_event_extra_field_rejected():
    kwargs = _valid_kwargs()
    kwargs["extra"] = "foo"
    with pytest.raises(ValidationError):
        CanonicalEvent(**kwargs)


def test_canonical_event_naive_timestamp_rejected():
    kwargs = _valid_kwargs()
    kwargs["timestamp"] = datetime(2026, 5, 15, 12, 0, 0)  # naive
    with pytest.raises(ValidationError):
        CanonicalEvent(**kwargs)


def test_canonical_event_non_utc_converted_to_utc():
    plus5 = timezone(timedelta(hours=5))
    kwargs = _valid_kwargs()
    kwargs["timestamp"] = datetime(2026, 5, 15, 17, 0, 0, tzinfo=plus5)
    ev = CanonicalEvent(**kwargs)
    assert ev.timestamp.utcoffset() == timedelta(0)
    assert ev.timestamp.hour == 12


def test_parent_span_id_empty_rejected():
    kwargs = _valid_kwargs()
    kwargs["parent_span_id"] = ""
    with pytest.raises(ValidationError):
        CanonicalEvent(**kwargs)


def test_parent_span_id_none_allowed():
    kwargs = _valid_kwargs()
    kwargs["parent_span_id"] = None
    ev = CanonicalEvent(**kwargs)
    assert ev.parent_span_id is None


def test_trace_id_max_length():
    kwargs = _valid_kwargs()
    kwargs["trace_id"] = "x" * 128
    ev = CanonicalEvent(**kwargs)
    assert len(ev.trace_id) == 128

    kwargs["trace_id"] = "x" * 129
    with pytest.raises(ValidationError):
        CanonicalEvent(**kwargs)


def test_event_type_enum_values():
    expected = {
        "llm_call",
        "tool_call",
        "agent_decision",
        "retrieval",
        "embedding",
        "human_approval",
    }
    actual = {e.value for e in EventType}
    assert actual == expected
    for value in expected:
        kwargs = _valid_kwargs()
        kwargs["event_type"] = value
        ev = CanonicalEvent(**kwargs)
        assert ev.event_type.value == value


def test_layer_result_default_valid_false_with_error():
    r = LayerResult(valid=False, error="bad hash")
    assert r.valid is False
    assert r.error == "bad hash"
    assert r.detail == {}


def test_verification_result_construction():
    now = datetime.now(timezone.utc)
    result = VerificationResult(
        event_id=uuid4(),
        is_valid=True,
        layer_1_content=LayerResult(valid=True),
        layer_2_chain=LayerResult(valid=True),
        verified_at=now,
    )
    assert result.is_valid is True
    assert result.layer_3_anchor is None
    assert result.dev_mode is False
    assert result.pending_public_anchor is False
