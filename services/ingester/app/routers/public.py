"""Public verify endpoint (auditor portal facing).

- No authentication required (auditor uses it without any LangLedger account)
- Heavily rate-limited (configurable, default 60/hour/IP)
- REDACTED response: never returns input_payload / output_payload / metadata.
  Only returns hashes, the chain proof, anchor receipts, and verification status.
  Auditors get proof of integrity without seeing the actual prompts/responses
  (which may contain PII or trade secrets).
"""
from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from anchors.common.interface import AnchorBackendError, AnchorBackendUnavailable

from ..db import get_session
from ..db.schema import AnchorRecord, Event, HashChain
from ..dependencies import get_anchor
from ..models.event import CanonicalEvent, EventType
from ..rate_limit import limiter
from ..services.hashchain import compute_chain_hash, compute_payload_hash

router = APIRouter(prefix="/public", tags=["public"])


class PublicLayerResult(BaseModel):
    valid: bool
    error: str | None = None


class PublicAnchorReceipt(BaseModel):
    backend: str
    transaction_id: str | None = None
    block_number: int | None = None
    sequence_number: int | None = None
    consensus_timestamp: datetime | None = None


class PublicVerifyResult(BaseModel):
    """Redacted verification result for public auditors.

    No payloads, no metadata, no model_name — only enough information to
    prove that an event with the given event_id exists, links into a
    deterministic chain, and is anchored on the configured backend.
    """

    event_id: UUID
    is_valid: bool
    chain_index: int
    payload_hash: str
    chain_hash: str
    prev_chain_hash: str
    layer_1_content: PublicLayerResult
    layer_2_chain: PublicLayerResult
    layer_3_anchor: PublicLayerResult | None = None
    anchor_receipt: PublicAnchorReceipt | None = None
    dev_mode: bool
    anchor_backend: str | None = None
    verified_at: datetime
    portal_share_url: str | None = None  # optional permalink for citation


@router.get("/verify/{event_id}", response_model=PublicVerifyResult)
@limiter.limit("60/hour")
async def public_verify(
    request: Request,
    event_id: UUID,
    session: AsyncSession = Depends(get_session),
    anchor=Depends(get_anchor),
) -> PublicVerifyResult:
    """Public, no-login verification. Returns hashes + proof, NEVER payloads."""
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

    # Reconstruct CanonicalEvent for hashing — but DO NOT include the
    # payloads in the response. They're used only locally for recomputation.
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
    recomputed = compute_payload_hash(reconstructed)
    content_valid = recomputed == ev.payload_hash
    expected_chain = compute_chain_hash(chain.prev_chain_hash, recomputed)
    chain_valid = expected_chain == chain.chain_hash

    layer_1 = PublicLayerResult(
        valid=content_valid,
        error=None if content_valid else "content mismatch",
    )
    layer_2 = PublicLayerResult(
        valid=chain_valid,
        error=None if chain_valid else "chain link mismatch",
    )

    layer_3: PublicLayerResult | None = None
    anchor_receipt_resp: PublicAnchorReceipt | None = None
    dev_mode = anchor.name == "none"

    if not dev_mode:
        # Try the anchor backend
        try:
            av = await anchor.verify(str(ev.event_id), recomputed, ev.tenant_id)
            layer_3 = PublicLayerResult(
                valid=av.match and av.found,
                error=None
                if (av.match and av.found)
                else ("anchor not found" if not av.found else "anchor hash mismatch"),
            )
        except AnchorBackendUnavailable as e:
            layer_3 = PublicLayerResult(valid=False, error=f"anchor unavailable: {e}")
        except AnchorBackendError as e:
            layer_3 = PublicLayerResult(valid=False, error=f"anchor error: {e}")

        # Look up the stored anchor receipt from PG for citation
        ar_stmt = (
            select(AnchorRecord)
            .where(
                AnchorRecord.event_id == ev.event_id,
                AnchorRecord.backend == anchor.name,
            )
            .limit(1)
        )
        ar_row = (await session.execute(ar_stmt)).scalar_one_or_none()
        if ar_row is not None:
            anchor_receipt_resp = PublicAnchorReceipt(
                backend=ar_row.backend,
                transaction_id=ar_row.transaction_id,
                block_number=ar_row.block_number,
                sequence_number=ar_row.sequence_number,
                consensus_timestamp=ar_row.anchored_at,
            )

    if dev_mode:
        is_valid = content_valid and chain_valid
    else:
        is_valid = (
            content_valid and chain_valid and (layer_3 is not None and layer_3.valid)
        )

    return PublicVerifyResult(
        event_id=ev.event_id,
        is_valid=is_valid,
        chain_index=chain.chain_index,
        payload_hash=ev.payload_hash,
        chain_hash=chain.chain_hash,
        prev_chain_hash=chain.prev_chain_hash,
        layer_1_content=layer_1,
        layer_2_chain=layer_2,
        layer_3_anchor=layer_3,
        anchor_receipt=anchor_receipt_resp,
        dev_mode=dev_mode,
        anchor_backend=anchor.name if not dev_mode else None,
        verified_at=datetime.now(timezone.utc),
        portal_share_url=None,
    )
