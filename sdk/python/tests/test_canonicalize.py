"""Canonical-JSON hashing tests. The known-vector test locks the SDK to
the server canonicalizer in services/ingester/app/services/hashchain.py."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID

import pytest

from langledger.canonicalize import canonical_json, compute_payload_hash


def test_canonical_json_sorts_keys():
    assert canonical_json({"b": 2, "a": 1}) == '{"a":1,"b":2}'


def test_canonical_json_no_whitespace():
    out = canonical_json({"a": 1, "b": [1, 2, 3]})
    assert " " not in out


def test_canonical_json_strips_strings():
    assert canonical_json({"k": "  hello  "}) == '{"k":"hello"}'


def test_canonical_json_normalizes_decimal():
    a = canonical_json(Decimal("10.500"))
    b = canonical_json(Decimal("10.5"))
    assert a == b


def test_canonical_json_uuid_to_str():
    uid = UUID("11111111-1111-1111-1111-111111111111")
    assert canonical_json(uid) == '"11111111-1111-1111-1111-111111111111"'


def test_canonical_json_timestamp_microsecond_z():
    dt = datetime(2026, 5, 15, 12, 0, 0, 123456, tzinfo=timezone.utc)
    assert canonical_json(dt) == '"2026-05-15T12:00:00.123456Z"'


def test_canonical_json_naive_timestamp_raises():
    with pytest.raises(ValueError):
        canonical_json(datetime(2026, 5, 15, 12, 0, 0))


def test_canonical_json_set_raises_type_error():
    with pytest.raises(TypeError):
        canonical_json({1, 2, 3})


def _base_event() -> dict:
    return {
        "event_id": UUID("11111111-1111-1111-1111-111111111111"),
        "trace_id": "trace-a",
        "span_id": "span-a",
        "parent_span_id": None,
        "event_type": "llm_call",
        "timestamp": datetime(2026, 5, 15, 12, 0, 0, tzinfo=timezone.utc),
        "model_name": "test-model",
        "tenant_id": "default",
        "input_payload": {"q": "hi"},
        "output_payload": {"a": "hello"},
        "metadata": {},
    }


def test_compute_payload_hash_deterministic():
    h1 = compute_payload_hash(_base_event())
    h2 = compute_payload_hash(_base_event())
    assert h1 == h2


def test_compute_payload_hash_ignores_cost_and_latency():
    base = _base_event()
    h_base = compute_payload_hash(base)

    with_cost = {**base, "cost_usd": 0.0123, "latency_ms": 999}
    h_with = compute_payload_hash(with_cost)
    assert h_base == h_with


def test_compute_payload_hash_matches_known_vector():
    """CRITICAL: locks the SDK canonicalizer to the server's pinned hash."""
    expected = "d4e2f4c93409932f7f833b0a0a2dc658a3e0de89e1995db7ab90225da474642f"
    assert compute_payload_hash(_base_event()) == expected
