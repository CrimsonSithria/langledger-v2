from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel


class AnchorReceipt(BaseModel):
    backend: str
    transaction_id: str
    block_number: int | None = None
    sequence_number: int | None = None
    consensus_timestamp: datetime
    gas_cost_wei: int | None = None


class AnchorRecord(BaseModel):
    event_id: str
    payload_hash: str
    prev_hash: str
    tenant_id: str
    receipt: AnchorReceipt


class AnchorHead(BaseModel):
    tenant_id: str
    event_id: str | None
    payload_hash: str
    chain_index: int
    last_updated: datetime


class AnchorVerification(BaseModel):
    found: bool
    stored_hash: str | None = None
    expected_hash: str
    match: bool
    backend: str
