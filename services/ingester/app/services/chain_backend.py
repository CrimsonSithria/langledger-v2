"""Chain orchestration: hash -> lock -> tip -> link -> persist -> anchor."""
from __future__ import annotations
import asyncio
import logging
from collections import defaultdict
from typing import TYPE_CHECKING

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from anchors.common.interface import (
    AnchorBackendError,
    AnchorBackendIntegrityError,
    AnchorBackendUnavailable,
)

from ..db.schema import AnchorRecord, Event, HashChain
from ..models.event import CanonicalEvent, EventIngestResponse
from .hashchain import GENESIS_HASH, compute_chain_hash, compute_payload_hash

if TYPE_CHECKING:
    from anchors.common.interface import AnchorBackend

logger = logging.getLogger(__name__)


# Per-tenant chain locks. asyncio.Lock is single-process; for multi-replica
# deployment the SELECT ... FOR UPDATE on hash_chain provides the inter-process guarantee.
# This in-memory lock just reduces DB lock contention in the common case (single replica).
_tenant_locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)


class ChainAppendError(Exception):
    """Raised when chain append fails (e.g., duplicate event_id, payload_hash collision)."""


class DuplicateEventError(ChainAppendError):
    """Event with this (trace_id, span_id) already exists."""


async def get_chain_tip(session: AsyncSession, tenant_id: str) -> tuple[str, int]:
    """
    Return (prev_chain_hash, next_chain_index) for the given tenant.
    Genesis: ("0"*64, 0).

    Cross-process serialization is provided by a per-tenant PostgreSQL advisory
    lock (`pg_advisory_xact_lock`). Advisory locks acquire unconditionally even
    when the chain is empty, which closes the genesis race that pure SELECT
    ... FOR UPDATE leaves open (no rows = no row locks).
    """
    # Acquire per-tenant advisory lock for the lifetime of this transaction.
    # hashtextextended returns int8 (vs hashtext's int4) — full 2^64 collision
    # space, important at multi-tenant scale where 32-bit collisions would cause
    # unrelated tenants to serialize against each other.
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:tenant_id, 0))"),
        {"tenant_id": tenant_id},
    )
    stmt = (
        select(HashChain.chain_hash, HashChain.chain_index)
        .where(HashChain.tenant_id == tenant_id)
        .order_by(HashChain.chain_index.desc())
        .limit(1)
    )
    result = await session.execute(stmt)
    row = result.first()
    if row is None:
        return GENESIS_HASH, 0
    return row.chain_hash, row.chain_index + 1


async def append_event(
    session: AsyncSession,
    event: CanonicalEvent,
    anchor: "AnchorBackend | None" = None,
) -> EventIngestResponse:
    """
    Append a single event to the chain, atomically. If an anchor backend is
    provided and is not the NullAnchor, also dual-write the payload hash to
    the on-chain anchor.

    Anchor dual-write semantics:
    - If anchor write succeeds: persist AnchorRecord row and return anchor_pending=False
    - If AnchorBackendUnavailable: PG write succeeds, no anchor row, return
      anchor_pending=True. A retry worker will pick this up later.
    - If AnchorBackendIntegrityError: PG write succeeds, no anchor row, log
      critical (this indicates the on-chain state has diverged from PG and
      requires operator attention). Return anchor_pending=True.
    - PG persistence is authoritative for "event accepted"; anchor is the
      additional integrity layer. Never fail the request because of anchor
      issues — that would lose events during transient outages.

    Concurrency: serialized per-tenant by both (a) in-process asyncio.Lock and
    (b) row-level SELECT FOR UPDATE on the current chain tip in PG.

    Idempotency: if an event with the same (trace_id, span_id) already exists,
    raises DuplicateEventError.
    """
    tenant_id = event.tenant_id
    lock = _tenant_locks[tenant_id]
    async with lock:
        # idempotency check before doing any hashing work
        existing = await session.execute(
            select(Event)
            .where(Event.trace_id == event.trace_id, Event.span_id == event.span_id)
            .limit(1)
        )
        if existing.scalar_one_or_none() is not None:
            raise DuplicateEventError(
                f"event with trace_id={event.trace_id} span_id={event.span_id} already exists"
            )

        # Layer 1: payload hash
        payload_hash = compute_payload_hash(event)

        # Layer 2: read tip with FOR UPDATE, compute chain hash
        prev_chain_hash, chain_index = await get_chain_tip(session, tenant_id)
        chain_hash = compute_chain_hash(prev_chain_hash, payload_hash)

        # Persist Event row
        event_row = Event(
            event_id=event.event_id,
            trace_id=event.trace_id,
            span_id=event.span_id,
            parent_span_id=event.parent_span_id,
            event_type=event.event_type.value,
            timestamp=event.timestamp,
            model_name=event.model_name,
            tenant_id=tenant_id,
            input_payload=event.input_payload,
            output_payload=event.output_payload,
            event_metadata=event.metadata,
            cost_usd=event.cost_usd,
            latency_ms=event.latency_ms,
            payload_hash=payload_hash,
        )
        session.add(event_row)

        # Persist HashChain row
        chain_row = HashChain(
            tenant_id=tenant_id,
            chain_index=chain_index,
            event_id=event.event_id,
            payload_hash=payload_hash,
            prev_chain_hash=prev_chain_hash,
            chain_hash=chain_hash,
        )
        session.add(chain_row)

        try:
            await session.flush()
        except IntegrityError as e:
            # Cross-replica race: another writer beat us to (trace_id, span_id)
            # between our SELECT and our INSERT. Surface as DuplicateEventError.
            raise DuplicateEventError(
                f"event with trace_id={event.trace_id} span_id={event.span_id} "
                f"was inserted concurrently"
            ) from e

        # Layer 3: anchor backend dual-write.
        # Skipped for NullAnchor (dev mode). Errors here NEVER fail the request —
        # PG is authoritative for "accepted", anchor is the additional integrity
        # layer that can be retried.
        #
        # KNOWN ASYMMETRY (dual-write hazard): the inverse direction — anchor
        # write succeeds, then the outer session commit (in get_session) fails —
        # would leave an orphaned on-chain record with NO PG row, and the
        # retry-worker scan for status='pending' would not catch it because
        # there's no PG row to scan. A reconciliation worker that walks the
        # anchor chain back to the most recent matching PG event is needed
        # before going to production. Tracked as Phase 7 hardening.
        anchor_pending = False
        if anchor is not None and anchor.name != "none":
            try:
                receipt = await anchor.write_hash(
                    str(event.event_id),
                    payload_hash,
                    prev_chain_hash,
                    tenant_id,
                )
                session.add(AnchorRecord(
                    event_id=event.event_id,
                    backend=anchor.name,
                    transaction_id=receipt.transaction_id,
                    block_number=receipt.block_number,
                    sequence_number=receipt.sequence_number,
                    anchored_at=receipt.consensus_timestamp,
                    gas_cost=receipt.gas_cost_wei,
                    anchored_hash=payload_hash,
                    status="confirmed",
                ))
                await session.flush()
            except AnchorBackendUnavailable as e:
                logger.warning(
                    "anchor.unavailable event_id=%s backend=%s err=%s — "
                    "event persisted to PG, will retry anchoring",
                    event.event_id, anchor.name, e,
                )
                anchor_pending = True
                session.add(AnchorRecord(
                    event_id=event.event_id,
                    backend=anchor.name,
                    anchored_hash=payload_hash,
                    status="pending",
                    last_error=str(e)[:500],
                ))
                await session.flush()
            except AnchorBackendIntegrityError as e:
                # On-chain state has diverged from PG. Operator must investigate.
                logger.critical(
                    "anchor.integrity_violation event_id=%s backend=%s err=%s — "
                    "PG and anchor chain are out of sync",
                    event.event_id, anchor.name, e,
                )
                anchor_pending = True
                session.add(AnchorRecord(
                    event_id=event.event_id,
                    backend=anchor.name,
                    anchored_hash=payload_hash,
                    status="failed",
                    last_error=f"integrity_violation: {e}"[:500],
                ))
                await session.flush()
            except AnchorBackendError as e:
                logger.error(
                    "anchor.write_failed event_id=%s backend=%s err=%s",
                    event.event_id, anchor.name, e,
                )
                anchor_pending = True
                session.add(AnchorRecord(
                    event_id=event.event_id,
                    backend=anchor.name,
                    anchored_hash=payload_hash,
                    status="pending",
                    last_error=str(e)[:500],
                ))
                await session.flush()

        return EventIngestResponse(
            event_id=event.event_id,
            chain_index=chain_index,
            payload_hash=payload_hash,
            chain_hash=chain_hash,
            anchor_pending=anchor_pending,
        )


async def append_event_batch(
    session: AsyncSession,
    events: list[CanonicalEvent],
    anchor: "AnchorBackend | None" = None,
) -> tuple[list[EventIngestResponse], list[dict]]:
    """
    Append a batch of events. Returns (results, errors). Order is preserved.
    Errors are per-event: a failure for one event doesn't abort the rest, but
    each call to append_event happens in its own logical transaction inside
    the same session (use session.begin_nested() if you want savepoints).

    For Phase 1 we keep it simple: serial appends. Parallelism across events is
    bounded by the chain lock anyway (same tenant), so this is not a perf loss
    for typical multi-tenant workloads.
    """
    results: list[EventIngestResponse] = []
    errors: list[dict] = []
    for ev in events:
        try:
            async with session.begin_nested():
                response = await append_event(session, ev, anchor=anchor)
            results.append(response)
        except DuplicateEventError as e:
            errors.append({
                "event_id": str(ev.event_id),
                "trace_id": ev.trace_id,
                "span_id": ev.span_id,
                "error": "duplicate",
                "detail": str(e),
            })
        except Exception as e:
            logger.exception("append_event failed for event %s", ev.event_id)
            errors.append({
                "event_id": str(ev.event_id),
                "trace_id": ev.trace_id,
                "span_id": ev.span_id,
                "error": "internal",
                "detail": str(e),
            })
    return results, errors
