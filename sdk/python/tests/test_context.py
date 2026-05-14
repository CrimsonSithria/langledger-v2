"""Trace/span ContextVar propagation tests."""
from __future__ import annotations

import re

from langledger import current_span_id, current_trace_id, new_span
from langledger.context import new_span_id, new_trace_id

HEX32 = re.compile(r"^[0-9a-f]{32}$")
HEX16 = re.compile(r"^[0-9a-f]{16}$")


def test_new_trace_id_is_32_hex_chars():
    tid = new_trace_id()
    assert HEX32.match(tid)


def test_new_span_id_is_16_hex_chars():
    sid = new_span_id()
    assert HEX16.match(sid)


def test_new_span_yields_fresh_pair():
    with new_span() as (tid, sid):
        assert HEX32.match(tid)
        assert HEX16.match(sid)
        assert current_trace_id() == tid
        assert current_span_id() == sid


def test_new_span_inherits_trace_from_outer():
    with new_span() as (outer_tid, outer_sid):
        with new_span() as (inner_tid, inner_sid):
            assert inner_tid == outer_tid
            assert inner_sid != outer_sid


def test_new_span_explicit_trace_id_overrides():
    fixed = "f" * 32
    with new_span(trace_id=fixed) as (tid, _sid):
        assert tid == fixed


def test_current_trace_id_none_when_no_active_span():
    assert current_trace_id() is None
    assert current_span_id() is None


def test_new_span_restores_on_exit():
    assert current_trace_id() is None
    with new_span() as (tid, sid):
        assert current_trace_id() == tid
        assert current_span_id() == sid
    assert current_trace_id() is None
    assert current_span_id() is None
