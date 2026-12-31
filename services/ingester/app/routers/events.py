"""Events router: ingest + retrieve."""
from __future__ import annotations

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_session
from ..db.schema import Event, HashChain
from ..dependencies import ApiKeyContext, get_anchor, require_api_key
from ..models.event import (
    BatchIngestResponse,
    CanonicalEvent,
    EventIngestResponse,
    EventListResponse,
    EventRecord,
    EventType,
)
from ..rate_limit import limiter
from ..services.chain_backend import (
    DuplicateEventError,
    append_event,
    append_event_batch,
)
from .ws import broadcast_event

router = APIRouter(prefix="/v1/events", tags=["events"])


@router.post("", status_code=status.HTTP_201_CREATED, response_model=EventIngestResponse)
@limiter.limit("100/minute")
async def ingest_event(
    request: Request,
    event: CanonicalEvent,
    session: AsyncSession = Depends(get_session),
    anchor=Depends(get_anchor),
    ctx: ApiKeyContext = Depends(require_api_key),
) -> EventIngestResponse:
    """Ingest a single event."""
    # Real API keys are tenant-scoped: server overrides the body's tenant_id.
    # Dev-bypass keeps the body's tenant_id (legacy single-key dev workflow).
    if not ctx.is_dev_bypass:
        event = event.model_copy(update={"tenant_id": ctx.tenant_id})
    try:
        response = await append_event(session, event, anchor=anchor)
    except DuplicateEventError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e)) from e
    await broadcast_event({
        "type": "event.ingested",
        "event_id": str(event.event_id),
        "trace_id": event.trace_id,
        "chain_index": response.chain_index,
        "payload_hash": response.payload_hash,
        "anchor_pending": response.anchor_pending,
    })
    return response


@router.post("/batch", status_code=status.HTTP_200_OK, response_model=BatchIngestResponse)
@limiter.limit("100/minute")
async def ingest_events_batch(
    request: Request,
    events: list[CanonicalEvent],
    session: AsyncSession = Depends(get_session),
    anchor=Depends(get_anchor),
    ctx: ApiKeyContext = Depends(require_api_key),
) -> BatchIngestResponse:
    """Ingest a batch of events. Per-event errors are surfaced but don't fail the batch."""
    if len(events) > 1000:
        raise HTTPException(status_code=413, detail="batch size limit is 1000 events")
    if not ctx.is_dev_bypass:
        events = [e.model_copy(update={"tenant_id": ctx.tenant_id}) for e in events]
    results, errors = await append_event_batch(session, events, anchor=anchor)
    for r in results:
        await broadcast_event({
            "type": "event.ingested",
            "event_id": str(r.event_id),
            "chain_index": r.chain_index,
            "payload_hash": r.payload_hash,
        })
    return BatchIngestResponse(
        accepted=len(results),
        rejected=len(errors),
        results=results,
        errors=errors,
    )


@router.get("/{event_id}", response_model=EventRecord)
async def get_event(
    event_id: UUID,
    session: AsyncSession = Depends(get_session),
) -> EventRecord:
    stmt = (
        select(Event, HashChain.chain_hash, HashChain.chain_index)
        .join(HashChain, HashChain.event_id == Event.event_id)
        .where(Event.event_id == event_id)
    )
    result = await session.execute(stmt)
    row = result.first()
    if row is None:
        raise HTTPException(status_code=404, detail="event not found")
    ev, chain_hash, chain_index = row
    return EventRecord(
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
        payload_hash=ev.payload_hash,
        chain_hash=chain_hash,
        chain_index=chain_index,
        created_at=ev.received_at,
    )


@router.get("", response_model=EventListResponse)
async def list_events(
    session: AsyncSession = Depends(get_session),
    tenant_id: str | None = Query(default=None),
    trace_id: str | None = Query(default=None),
    event_type: EventType | None = Query(default=None),
    since: datetime | None = Query(default=None, description="ISO-8601 timestamp filter"),
    until: datetime | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> EventListResponse:
    base = select(Event).join(HashChain, HashChain.event_id == Event.event_id)
    if tenant_id is not None:
        base = base.where(Event.tenant_id == tenant_id)
    if trace_id is not None:
        base = base.where(Event.trace_id == trace_id)
    if event_type is not None:
        base = base.where(Event.event_type == event_type.value)
    if since is not None:
        base = base.where(Event.timestamp >= since)
    if until is not None:
        base = base.where(Event.timestamp <= until)

    count_stmt = select(func.count()).select_from(base.subquery())
    total = (await session.execute(count_stmt)).scalar_one()

    list_stmt = (
        base.add_columns(HashChain.chain_hash, HashChain.chain_index)
        .order_by(Event.timestamp.desc())
        .limit(limit)
        .offset(offset)
    )
    result = await session.execute(list_stmt)
    rows = result.all()

    events_out: list[EventRecord] = []
    for ev, chain_hash, chain_index in rows:
        events_out.append(
            EventRecord(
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
                payload_hash=ev.payload_hash,
                chain_hash=chain_hash,
                chain_index=chain_index,
                created_at=ev.received_at,
            )
        )

    return EventListResponse(events=events_out, total=total, limit=limit, offset=offset)
