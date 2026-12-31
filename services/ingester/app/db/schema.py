"""SQLAlchemy ORM models — must match ARCHITECTURE.md §2 exactly.

The DDL in ARCHITECTURE.md §2.2 is the canonical source of truth. Indexes
listed in §2.3 are load-bearing for query performance and verification.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
    CHAR,
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    PrimaryKeyConstraint,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy import (
    text as sa_text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class Event(Base):
    """`events` — canonical event content + payload_hash (Layer 1)."""

    __tablename__ = "events"

    event_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid4
    )
    trace_id: Mapped[str] = mapped_column(Text, nullable=False)
    span_id: Mapped[str] = mapped_column(Text, nullable=False)
    parent_span_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    model_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    tenant_id: Mapped[str] = mapped_column(Text, nullable=False)
    input_payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    output_payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    # SQL column is `metadata`; Python attr renamed to avoid clashing with
    # SQLAlchemy's reserved `Base.metadata`.
    event_metadata: Mapped[dict] = mapped_column(
        "metadata", JSONB, nullable=False, server_default="{}"
    )
    cost_usd: Mapped[Decimal | None] = mapped_column(
        Numeric(precision=20, scale=10), nullable=True
    )
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    payload_hash: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("trace_id", "span_id", name="uq_events_trace_span"),
        Index("idx_events_tenant_time", "tenant_id", sa_text("timestamp DESC")),
        Index("idx_events_tenant_type", "tenant_id", "event_type"),
    )


class HashChain(Base):
    """`hash_chain` — per-tenant append-only chain (Layer 2).

    The PK is composite `(tenant_id, chain_index)`. `chain_index` is a
    per-tenant counter computed at insert time (NOT a global autoincrement).
    See ARCHITECTURE.md §3.4 — the ingester does
    `SELECT ... WHERE tenant_id=$1 ORDER BY chain_index DESC LIMIT 1 FOR UPDATE`
    to serialize appends per tenant.
    """

    __tablename__ = "hash_chain"

    tenant_id: Mapped[str] = mapped_column(Text, nullable=False)
    chain_index: Mapped[int] = mapped_column(BigInteger, nullable=False)
    event_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("events.event_id"),
        nullable=False,
    )
    payload_hash: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    prev_chain_hash: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    chain_hash: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        PrimaryKeyConstraint("tenant_id", "chain_index", name="pk_hash_chain"),
        Index("idx_hash_chain_event", "event_id", unique=True),
        Index("idx_hash_chain_index", "chain_index"),
    )


class AnchorRecord(Base):
    """`anchor_records` — per-event, per-backend anchor receipts (Layer 3).

    Composite PK `(event_id, backend)` allows the same event to be anchored
    to multiple backends. The `(status, backend)` index is used by the retry
    worker (see ARCHITECTURE.md §9) which scans for `status='pending'`.
    """

    __tablename__ = "anchor_records"

    event_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("events.event_id"),
        nullable=False,
    )
    backend: Mapped[str] = mapped_column(Text, nullable=False)  # 'fabric' | 'hedera' | 'ethl2'
    transaction_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    block_number: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    sequence_number: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    anchored_hash: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    anchored_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    gas_cost: Mapped[Decimal | None] = mapped_column(
        Numeric(precision=30, scale=18), nullable=True
    )
    status: Mapped[str] = mapped_column(Text, nullable=False)  # 'pending' | 'confirmed' | 'failed'
    retry_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    raw_receipt: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    __table_args__ = (
        PrimaryKeyConstraint("event_id", "backend", name="pk_anchor_records"),
        Index("idx_anchor_status", "status", "backend"),
    )


class MerkleAnchor(Base):
    """`merkle_anchors` — periodic Merkle roots published to a public chain (Layer 4).

    The unique `(tenant_id, last_chain_index)` constraint enforces that the
    batcher never publishes overlapping batches. The
    `(tenant_id, first_chain_index, last_chain_index)` index is the
    inclusion-proof lookup path: "which batch covers chain_index N?".
    """

    __tablename__ = "merkle_anchors"

    anchor_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True
    )
    tenant_id: Mapped[str] = mapped_column(Text, nullable=False)
    root_hash: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    public_backend: Mapped[str] = mapped_column(Text, nullable=False)  # 'hedera' | 'ethl2'
    hcs_topic_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    hcs_sequence_number: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    eth_tx_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    eth_block_number: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    consensus_timestamp: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    event_count: Mapped[int] = mapped_column(Integer, nullable=False)
    first_chain_index: Mapped[int] = mapped_column(BigInteger, nullable=False)
    last_chain_index: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("tenant_id", "last_chain_index", name="uq_merkle_tenant_last"),
        Index(
            "idx_merkle_tenant_range",
            "tenant_id",
            "first_chain_index",
            "last_chain_index",
        ),
    )


class ApiKey(Base):
    """`api_keys` — hashed API keys for ingest authentication.

    The raw key is never stored. Only SHA-256(raw) is kept in `key_hash`.
    `tenant_id` scopes the key — all ingests with this key are stamped with
    this tenant (the request body's tenant_id is overridden server-side).
    `scope` is a JSON document reserved for future granular permissions.
    """

    __tablename__ = "api_keys"

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid4
    )
    tenant_id: Mapped[str] = mapped_column(Text, nullable=False)
    key_hash: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    name: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa_text("true")
    )
    scope: Mapped[dict] = mapped_column(
        JSONB, nullable=False, server_default=sa_text("'{\"ingest\": true, \"read\": true}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    last_used_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    __table_args__ = (
        UniqueConstraint("key_hash", name="uq_api_keys_key_hash"),
        Index("idx_api_keys_tenant", "tenant_id"),
    )
