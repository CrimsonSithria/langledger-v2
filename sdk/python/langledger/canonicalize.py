"""Client-side canonical hash computation.

This MUST produce byte-for-byte the same JSON the server uses for SHA-256
hashing (services/ingester/app/services/hashchain.py). Used by SDK callers
who want to verify a server-returned payload_hash matches their local copy
of the event data.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Any
from uuid import UUID

HASH_FIELDS = (
    "event_id",
    "trace_id",
    "span_id",
    "parent_span_id",
    "event_type",
    "timestamp",
    "model_name",
    "tenant_id",
    "input_payload",
    "output_payload",
    "metadata",
)


def _format_timestamp(dt: datetime) -> str:
    if dt.tzinfo is None:
        raise ValueError("timestamp must be timezone-aware")
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"


def _canon(v: Any) -> Any:
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, Decimal):
        return str(v.normalize())
    if isinstance(v, datetime):
        return _format_timestamp(v)
    if isinstance(v, UUID):
        return str(v)
    if isinstance(v, Enum):
        return v.value
    if isinstance(v, str):
        return v.strip()
    if isinstance(v, dict):
        return {str(k): _canon(val) for k, val in v.items()}
    if isinstance(v, (list, tuple)):
        return [_canon(x) for x in v]
    raise TypeError(f"un-canonicalizable type: {type(v).__name__}")


def canonical_json(obj: Any) -> str:
    return json.dumps(_canon(obj), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def compute_payload_hash(event_dict: dict) -> str:
    """Compute the SHA-256 payload hash from a CanonicalEvent-shaped dict.

    `event_dict` should contain the fields named in HASH_FIELDS. Extra fields
    (like cost_usd, latency_ms) are ignored — they aren't part of the hash.
    """
    payload = {field: event_dict.get(field) for field in HASH_FIELDS}
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()
