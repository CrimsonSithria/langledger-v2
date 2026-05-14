"""Trace/span propagation via contextvars."""
from __future__ import annotations
import secrets
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator

# OpenTelemetry-compatible: trace_id = 16 bytes / 32 hex chars; span_id = 8 bytes / 16 hex chars.
_current_trace_id: ContextVar[str | None] = ContextVar("langledger_trace_id", default=None)
_current_span_id: ContextVar[str | None] = ContextVar("langledger_span_id", default=None)


def new_trace_id() -> str:
    return secrets.token_hex(16)


def new_span_id() -> str:
    return secrets.token_hex(8)


def current_trace_id() -> str | None:
    return _current_trace_id.get()


def current_span_id() -> str | None:
    return _current_span_id.get()


@contextmanager
def new_span(trace_id: str | None = None, parent_span_id: str | None = None) -> Iterator[tuple[str, str]]:
    """
    Context manager that pushes a new (trace_id, span_id) onto the context.

    Behavior:
    - If trace_id is explicitly passed, use it. Otherwise use the current
      trace_id from context, or generate a new one if there's no active trace.
    - parent_span_id defaults to the current_span_id in context.
    - The new span_id is fresh.
    - On exit, restore the prior values.

    Yields (trace_id, span_id).
    """
    tid = trace_id or _current_trace_id.get() or new_trace_id()
    psid = parent_span_id if parent_span_id is not None else _current_span_id.get()
    sid = new_span_id()
    tid_token = _current_trace_id.set(tid)
    sid_token = _current_span_id.set(sid)
    try:
        yield tid, sid
    finally:
        _current_span_id.reset(sid_token)
        _current_trace_id.reset(tid_token)
