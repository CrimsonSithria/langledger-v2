from __future__ import annotations

from datetime import datetime, timezone, timedelta
from decimal import Decimal
from uuid import UUID

import pytest

from services.ingester.app.models.event import CanonicalEvent, EventType
from services.ingester.app.services.hashchain import (
    GENESIS_HASH,
    canonical_json,
    compute_chain_hash,
    compute_payload_hash,
    verify_chain_link,
    verify_content_hash,
    _canon,
)


EXPECTED_HASH = "d4e2f4c93409932f7f833b0a0a2dc658a3e0de89e1995db7ab90225da474642f"


def _base_event() -> dict:
    return {
        "event_id": UUID("11111111-1111-1111-1111-111111111111"),
        "trace_id": "trace-a",
        "span_id": "span-a",
        "parent_span_id": None,
        "event_type": "llm_call",
        "timestamp": datetime(2026, 5, 15, 12, 0, 0, 0, tzinfo=timezone.utc),
        "model_name": "test-model",
        "tenant_id": "default",
        "input_payload": {"q": "hi"},
        "output_payload": {"a": "hello"},
        "metadata": {},
    }


def test_determinism_same_event_same_hash():
    ev = _base_event()
    h1 = compute_payload_hash(ev)
    h2 = compute_payload_hash(ev)
    assert h1 == h2
    assert len(h1) == 64
    int(h1, 16)  # parses as hex


def test_payload_hash_changes_on_field_change():
    ev = _base_event()
    base = compute_payload_hash(ev)

    ev_input = _base_event()
    ev_input["input_payload"] = {"q": "different"}
    assert compute_payload_hash(ev_input) != base

    ev_meta = _base_event()
    ev_meta["metadata"] = {"k": "v"}
    assert compute_payload_hash(ev_meta) != base

    ev_tenant = _base_event()
    ev_tenant["tenant_id"] = "other"
    assert compute_payload_hash(ev_tenant) != base


def test_payload_hash_ignores_cost_and_latency():
    ev = _base_event()
    base = compute_payload_hash(ev)

    ev_cost = _base_event()
    ev_cost["cost_usd"] = Decimal("12.34")
    ev_cost["latency_ms"] = 99
    assert compute_payload_hash(ev_cost) == base


def test_timestamp_must_be_utc_aware():
    ev = _base_event()
    ev["timestamp"] = datetime(2026, 5, 15, 12, 0, 0)  # naive
    with pytest.raises(ValueError):
        compute_payload_hash(ev)


def test_timestamp_non_utc_converted():
    plus5 = timezone(timedelta(hours=5))
    # 12:00 UTC == 17:00 +05:00
    ev_plus5 = _base_event()
    ev_plus5["timestamp"] = datetime(2026, 5, 15, 17, 0, 0, 0, tzinfo=plus5)
    h_plus5 = compute_payload_hash(ev_plus5)

    ev_utc = _base_event()
    h_utc = compute_payload_hash(ev_utc)
    assert h_plus5 == h_utc


def test_decimal_normalization():
    ev_a = _base_event()
    ev_a["metadata"] = {"price": Decimal("10.500000")}
    ev_b = _base_event()
    ev_b["metadata"] = {"price": Decimal("10.5")}
    assert compute_payload_hash(ev_a) == compute_payload_hash(ev_b)


def test_chain_hash_genesis():
    payload_hash = "a" * 64
    h = compute_chain_hash(GENESIS_HASH, payload_hash)
    assert len(h) == 64
    int(h, 16)


def test_chain_hash_deterministic():
    h1 = compute_chain_hash("a" * 64, "b" * 64)
    h2 = compute_chain_hash("a" * 64, "b" * 64)
    assert h1 == h2


def test_chain_hash_rejects_short_hashes():
    with pytest.raises(ValueError):
        compute_chain_hash("a" * 32, "b" * 64)
    with pytest.raises(ValueError):
        compute_chain_hash("a" * 64, "b" * 32)


def test_un_canonicalizable_type_raises():
    with pytest.raises(TypeError):
        _canon({"bad"})

    class Weird:
        pass

    with pytest.raises(TypeError):
        canonical_json(Weird())


def test_verify_chain_link_ok():
    prev = "0" * 64
    payload = "a" * 64
    chain = compute_chain_hash(prev, payload)
    assert verify_chain_link(prev, payload, chain) is True
    assert verify_chain_link(prev, payload, "f" * 64) is False


def test_verify_content_hash_ok():
    ev = _base_event()
    h = compute_payload_hash(ev)
    assert verify_content_hash(ev, h) is True
    assert verify_content_hash(ev, "0" * 64) is False


def test_known_test_vector():
    ev = _base_event()
    assert compute_payload_hash(ev) == EXPECTED_HASH
