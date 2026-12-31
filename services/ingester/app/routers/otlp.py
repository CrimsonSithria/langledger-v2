"""OTLP traces ingestion endpoint."""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from fastapi.responses import Response
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
    ExportTraceServiceResponse,
)
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_session
from ..dependencies import ApiKeyContext, get_anchor, require_api_key
from ..rate_limit import limiter
from ..services.chain_backend import DuplicateEventError, append_event
from ..services.otlp_normalizer import _attr_dict, normalize_span
from .ws import broadcast_event

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/v1", tags=["otlp"])


@router.post("/traces", status_code=status.HTTP_200_OK)
@limiter.limit("300/minute")
async def ingest_otlp_traces(
    request: Request,
    content_type: str | None = Header(default="application/x-protobuf"),
    session: AsyncSession = Depends(get_session),
    anchor=Depends(get_anchor),
    ctx: ApiKeyContext = Depends(require_api_key),
) -> Response:
    body = await request.body()

    # Support both protobuf binary and JSON OTLP
    if content_type and "json" in content_type.lower():
        from google.protobuf import json_format
        req = ExportTraceServiceRequest()
        try:
            json_format.Parse(body, req)
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"invalid OTLP JSON: {e}") from e
    else:
        req = ExportTraceServiceRequest()
        try:
            req.ParseFromString(body)
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"invalid OTLP protobuf: {e}") from e

    accepted = 0
    rejected = 0

    for rs in req.resource_spans:
        resource_attrs = _attr_dict(rs.resource.attributes) if rs.resource else {}
        for scope_spans in rs.scope_spans:
            for span in scope_spans.spans:
                event = normalize_span(span, resource_attrs)
                if event is None:
                    rejected += 1
                    continue
                # Real API keys are tenant-scoped: override per-span tenant.
                # Dev-bypass preserves the OTLP resource attribute tenant_id.
                if not ctx.is_dev_bypass:
                    event = event.model_copy(update={"tenant_id": ctx.tenant_id})
                try:
                    async with session.begin_nested():
                        response = await append_event(session, event, anchor=anchor)
                    accepted += 1
                    await broadcast_event({
                        "type": "event.ingested",
                        "event_id": str(event.event_id),
                        "trace_id": event.trace_id,
                        "chain_index": response.chain_index,
                        "payload_hash": response.payload_hash,
                    })
                except DuplicateEventError:
                    rejected += 1
                except Exception as e:
                    logger.exception("append failed for OTLP span: %s", e)
                    rejected += 1

    logger.info("OTLP traces ingested: accepted=%d rejected=%d", accepted, rejected)

    resp = ExportTraceServiceResponse()
    if rejected:
        resp.partial_success.rejected_spans = rejected
        resp.partial_success.error_message = f"{rejected} span(s) rejected"
    return Response(content=resp.SerializeToString(), media_type="application/x-protobuf")
