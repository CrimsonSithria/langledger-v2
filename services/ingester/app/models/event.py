from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator


class EventType(str, Enum):
    LLM_CALL = "llm_call"
    TOOL_CALL = "tool_call"
    AGENT_DECISION = "agent_decision"
    RETRIEVAL = "retrieval"
    EMBEDDING = "embedding"
    HUMAN_APPROVAL = "human_approval"


class CanonicalEvent(BaseModel):
    """
    The canonical event shape that gets hashed. Hash inputs MUST match §3 of
    ARCHITECTURE.md. cost_usd and latency_ms are operational metrics and are
    NOT included in payload_hash.
    """

    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
        frozen=True,
    )

    event_id: UUID = Field(default_factory=uuid4)
    trace_id: str = Field(min_length=1, max_length=128)
    span_id: str = Field(min_length=1, max_length=128)
    parent_span_id: str | None = Field(default=None, min_length=1, max_length=128)
    event_type: EventType
    timestamp: datetime
    model_name: str | None = Field(default=None, max_length=200)
    tenant_id: str = Field(default="default", min_length=1, max_length=64)
    input_payload: dict = Field(default_factory=dict)
    output_payload: dict = Field(default_factory=dict)
    metadata: dict = Field(default_factory=dict)
    cost_usd: Decimal | None = None
    latency_ms: int | None = Field(default=None, ge=0)

    @field_validator("timestamp")
    @classmethod
    def _ensure_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
            raise ValueError("timestamp must be timezone-aware")
        if value.utcoffset() != timezone.utc.utcoffset(value):
            value = value.astimezone(timezone.utc)
        return value


class EventIngestResponse(BaseModel):
    event_id: UUID
    chain_index: int
    payload_hash: str = Field(min_length=64, max_length=64)
    chain_hash: str = Field(min_length=64, max_length=64)
    anchor_pending: bool = False


class BatchIngestResponse(BaseModel):
    accepted: int
    rejected: int
    results: list[EventIngestResponse]
    errors: list[dict] = Field(default_factory=list)


class EventRecord(BaseModel):
    """Full event as returned by GET /v1/events/{id}. Includes hash + chain position."""

    event_id: UUID
    trace_id: str
    span_id: str
    parent_span_id: str | None
    event_type: EventType
    timestamp: datetime
    model_name: str | None
    tenant_id: str
    input_payload: dict
    output_payload: dict
    metadata: dict
    cost_usd: Decimal | None
    latency_ms: int | None
    payload_hash: str
    chain_hash: str
    chain_index: int
    created_at: datetime


class EventListResponse(BaseModel):
    events: list[EventRecord]
    total: int
    limit: int
    offset: int
