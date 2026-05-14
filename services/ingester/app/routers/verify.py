"""Verification router: per-event 3/4-layer audit and full chain audit."""
from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_session
from ..db.schema import Event, HashChain
from ..models.event import CanonicalEvent, EventType
from ..models.verification import (
    ChainVerificationResult,
    LayerResult,
    VerificationResult,
)
from ..services.hashchain import (
    GENESIS_HASH,
    compute_chain_hash,
    compute_payload_hash,
)

router = APIRouter(prefix="/v1/verify", tags=["verify"])


@router.get("/chain", response_model=ChainVerificationResult)
async def verify_chain(
    session: AsyncSession = Depends(get_session),
    tenant_id: str = Query(default="default"),
) -> ChainVerificationResult:
    """Full chain audit for a tenant. Walks genesis -> tip."""
    stmt = (
        select(Event, HashChain)
        .join(HashChain, HashChain.event_id == Event.event_id)
        .where(HashChain.tenant_id == tenant_id)
        .order_by(HashChain.chain_index)
    )
    result = await session.execute(stmt)
    rows = result.all()

    valid_count = 0
    invalid_count = 0
    first_failure: int | None = None
    failures: list[dict] = []
    prev_chain_hash = GENESIS_HASH

    for ev, chain in rows:
        reconstructed = CanonicalEvent(
            event_id=ev.event_id,
            trace_id=ev.trace_id,
            span_id=ev.span_id,
            parent_span_id=ev.parent_span_id,
            event_type=EventType(ev.event_type),
            timestamp=ev.timestamp,
            model_name=ev.model_name,
            tenant_id=ev.tenant_id,
            input_payload=ev.input_payload,
            output_payload=ev.output_payload,
            metadata=ev.event_metadata,
            cost_usd=ev.cost_usd,
            latency_ms=ev.latency_ms,
        )
        recomputed_ph = compute_payload_hash(reconstructed)
        expected_ch = compute_chain_hash(prev_chain_hash, recomputed_ph)
        content_ok = recomputed_ph == ev.payload_hash
        chain_link_ok = (
            expected_ch == chain.chain_hash
            and chain.prev_chain_hash == prev_chain_hash
        )
        if content_ok and chain_link_ok:
            valid_count += 1
        else:
            invalid_count += 1
            if first_failure is None:
                first_failure = chain.chain_index
            failures.append(
                {
                    "chain_index": chain.chain_index,
                    "event_id": str(ev.event_id),
                    "content_ok": content_ok,
                    "chain_link_ok": chain_link_ok,
                }
            )
        prev_chain_hash = chain.chain_hash

    return ChainVerificationResult(
        total_events=len(rows),
        valid_events=valid_count,
        invalid_events=invalid_count,
        first_failure_index=first_failure,
        failures=failures,
        verified_at=datetime.now(timezone.utc),
    )


@router.get("/{event_id}", response_model=VerificationResult)
async def verify_event(
    event_id: UUID,
    session: AsyncSession = Depends(get_session),
) -> VerificationResult:
    """3/4-layer verification.

    Phase 1: only Layers 1 (content) and 2 (chain link) are checked.
    Layer 3 (anchor) and Layer 4 (public Merkle) are None until anchor
    backends are wired in Phase 2+.
    """
    stmt = (
        select(Event, HashChain)
        .join(HashChain, HashChain.event_id == Event.event_id)
        .where(Event.event_id == event_id)
    )
    result = await session.execute(stmt)
    row = result.first()
    if row is None:
        raise HTTPException(status_code=404, detail="event not found")
    ev, chain = row

    reconstructed = CanonicalEvent(
        event_id=ev.event_id,
        trace_id=ev.trace_id,
        span_id=ev.span_id,
        parent_span_id=ev.parent_span_id,
        event_type=EventType(ev.event_type),
        timestamp=ev.timestamp,
        model_name=ev.model_name,
        tenant_id=ev.tenant_id,
        input_payload=ev.input_payload,
        output_payload=ev.output_payload,
        metadata=ev.event_metadata,
        cost_usd=ev.cost_usd,
        latency_ms=ev.latency_ms,
    )

    recomputed_payload_hash = compute_payload_hash(reconstructed)
    content_valid = recomputed_payload_hash == ev.payload_hash
    layer_1 = LayerResult(
        valid=content_valid,
        error=None if content_valid else "payload_hash mismatch",
        detail={"stored": ev.payload_hash, "recomputed": recomputed_payload_hash},
    )

    expected_chain_hash = compute_chain_hash(chain.prev_chain_hash, recomputed_payload_hash)
    chain_valid = expected_chain_hash == chain.chain_hash
    layer_2 = LayerResult(
        valid=chain_valid,
        error=None if chain_valid else "chain_hash mismatch",
        detail={
            "stored": chain.chain_hash,
            "expected": expected_chain_hash,
            "prev_chain_hash": chain.prev_chain_hash,
        },
    )

    is_valid = layer_1.valid and layer_2.valid

    return VerificationResult(
        event_id=ev.event_id,
        is_valid=is_valid,
        layer_1_content=layer_1,
        layer_2_chain=layer_2,
        layer_3_anchor=None,
        layer_4_public_merkle=None,
        dev_mode=True,
        anchor_backend=None,
        pending_public_anchor=False,
        verified_at=datetime.now(timezone.utc),
    )
