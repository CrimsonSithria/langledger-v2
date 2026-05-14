from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field


class LayerResult(BaseModel):
    """Result of one verification layer."""

    valid: bool
    error: str | None = None
    detail: dict = Field(default_factory=dict)


class VerificationResult(BaseModel):
    """Response from GET /v1/verify/{event_id}."""

    event_id: UUID
    is_valid: bool
    layer_1_content: LayerResult
    layer_2_chain: LayerResult
    layer_3_anchor: LayerResult | None = None
    layer_4_public_merkle: LayerResult | None = None
    dev_mode: bool = False
    anchor_backend: str | None = None
    pending_public_anchor: bool = False
    verified_at: datetime


class ChainVerificationResult(BaseModel):
    """Response from GET /v1/verify/chain (full chain audit)."""

    total_events: int
    valid_events: int
    invalid_events: int
    first_failure_index: int | None = None
    failures: list[dict] = Field(default_factory=list)
    verified_at: datetime
