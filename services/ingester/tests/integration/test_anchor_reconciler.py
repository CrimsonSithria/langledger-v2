"""Integration tests for AnchorReconciler against real Postgres + a controllable stub."""
from __future__ import annotations
import asyncio
import uuid
from datetime import datetime, timezone

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from anchors.common.interface import AnchorBackendUnavailable
from services.ingester.app.db.schema import AnchorRecord, Event, HashChain
from services.ingester.app.models.anchor import AnchorReceipt
from services.ingester.app.services.anchor_reconciler import AnchorReconciler


class FlakyAnchor:
    """Stub that fails N times then succeeds."""

    def __init__(self, fail_n: int):
        self._remaining = fail_n
        self.name = "fabric"

    async def write_hash(self, event_id, payload_hash, prev_hash, tenant_id):
        if self._remaining > 0:
            self._remaining -= 1
            raise AnchorBackendUnavailable("simulated outage")
        return AnchorReceipt(
            backend="fabric",
            transaction_id=f"tx-{event_id[:8]}",
            block_number=None,
            sequence_number=99,
            consensus_timestamp=datetime(2026, 5, 15, 12, 0, 0, tzinfo=timezone.utc),
            gas_cost_wei=None,
        )

    async def get_hash(self, event_id, tenant_id): return None
    async def get_head(self, tenant_id): raise NotImplementedError
    async def verify(self, event_id, expected_hash, tenant_id): raise NotImplementedError
    async def healthcheck(self): return True


@pytest.mark.asyncio
async def test_reconciler_confirms_pending_row_when_anchor_recovers(engine, db_session):
    """Insert a pending row + ev/chain row, run one tick, assert it becomes confirmed."""
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False)
    ev_id = uuid.uuid4()
    tenant = f"t-{uuid.uuid4().hex[:8]}"
    async with SessionLocal() as s:
        ev = Event(
            event_id=ev_id, trace_id="trace-1", span_id="span-1", parent_span_id=None,
            event_type="llm_call", timestamp=datetime(2026, 5, 15, 12, 0, 0, tzinfo=timezone.utc),
            model_name=None, tenant_id=tenant, input_payload={}, output_payload={},
            event_metadata={}, cost_usd=None, latency_ms=None, payload_hash="a" * 64,
        )
        ch = HashChain(
            tenant_id=tenant, chain_index=0, event_id=ev_id,
            payload_hash="a" * 64, prev_chain_hash="0" * 64, chain_hash="b" * 64,
        )
        ar = AnchorRecord(
            event_id=ev_id, backend="fabric", anchored_hash="a" * 64,
            status="pending", retry_count=0, last_error="prior outage",
        )
        s.add(ev)
        await s.flush()
        s.add(ch)
        await s.flush()
        s.add(ar)
        await s.commit()

    rec = AnchorReconciler(SessionLocal, FlakyAnchor(fail_n=0), poll_interval_seconds=99)
    await rec._tick()

    async with SessionLocal() as s:
        row = (await s.execute(select(AnchorRecord).where(AnchorRecord.event_id == ev_id))).scalar_one()
        assert row.status == "confirmed"
        assert row.transaction_id.startswith("tx-")
        assert row.sequence_number == 99
        assert row.last_error is None


@pytest.mark.asyncio
async def test_reconciler_bumps_retry_on_failure(engine, db_session):
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False)
    ev_id = uuid.uuid4()
    tenant = f"t-{uuid.uuid4().hex[:8]}"
    async with SessionLocal() as s:
        ev = Event(
            event_id=ev_id, trace_id="trace-r", span_id="span-r", parent_span_id=None,
            event_type="llm_call", timestamp=datetime(2026, 5, 15, 12, 0, 0, tzinfo=timezone.utc),
            model_name=None, tenant_id=tenant, input_payload={}, output_payload={},
            event_metadata={}, cost_usd=None, latency_ms=None, payload_hash="c" * 64,
        )
        ch = HashChain(
            tenant_id=tenant, chain_index=0, event_id=ev_id,
            payload_hash="c" * 64, prev_chain_hash="0" * 64, chain_hash="d" * 64,
        )
        ar = AnchorRecord(
            event_id=ev_id, backend="fabric", anchored_hash="c" * 64,
            status="pending", retry_count=0,
        )
        s.add(ev)
        await s.flush()
        s.add(ch)
        await s.flush()
        s.add(ar)
        await s.commit()

    # Anchor still flaky — fails this tick too
    rec = AnchorReconciler(SessionLocal, FlakyAnchor(fail_n=5), poll_interval_seconds=99, max_retries=3)
    await rec._tick()

    async with SessionLocal() as s:
        row = (await s.execute(select(AnchorRecord).where(AnchorRecord.event_id == ev_id))).scalar_one()
        assert row.retry_count == 1
        assert row.status == "pending"
        assert "simulated outage" in row.last_error


@pytest.mark.asyncio
async def test_reconciler_marks_failed_after_max_retries(engine):
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False)
    ev_id = uuid.uuid4()
    tenant = f"t-{uuid.uuid4().hex[:8]}"
    async with SessionLocal() as s:
        ev = Event(
            event_id=ev_id, trace_id="trace-f", span_id="span-f", parent_span_id=None,
            event_type="llm_call", timestamp=datetime(2026, 5, 15, 12, 0, 0, tzinfo=timezone.utc),
            model_name=None, tenant_id=tenant, input_payload={}, output_payload={},
            event_metadata={}, cost_usd=None, latency_ms=None, payload_hash="e" * 64,
        )
        ch = HashChain(
            tenant_id=tenant, chain_index=0, event_id=ev_id,
            payload_hash="e" * 64, prev_chain_hash="0" * 64, chain_hash="f" * 64,
        )
        ar = AnchorRecord(
            event_id=ev_id, backend="fabric", anchored_hash="e" * 64,
            status="pending", retry_count=2,  # already 2; max_retries=3 means next fail -> failed
        )
        s.add(ev)
        await s.flush()
        s.add(ch)
        await s.flush()
        s.add(ar)
        await s.commit()

    rec = AnchorReconciler(SessionLocal, FlakyAnchor(fail_n=99), poll_interval_seconds=99, max_retries=3)
    await rec._tick()

    async with SessionLocal() as s:
        row = (await s.execute(select(AnchorRecord).where(AnchorRecord.event_id == ev_id))).scalar_one()
        assert row.status == "failed"
        assert row.retry_count == 3
