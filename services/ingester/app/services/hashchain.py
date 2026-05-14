"""
Deterministic hash chain computation for LangLedger v2.

Two hash functions:
- compute_payload_hash(event): SHA-256 over canonical JSON of integrity-relevant fields
- compute_chain_hash(prev_hash, payload_hash): SHA-256 over (prev_hash || payload_hash) string concat

GENESIS = "0" * 64.

Canonicalization rules (must match ARCHITECTURE.md §3):
1. Decimal values: .normalize() then str()
2. datetime: must be UTC, format as "YYYY-MM-DDTHH:MM:SS.ffffffZ" (always microsecond precision)
3. UUID: str()
4. Enum: .value
5. JSON: sort_keys=True, separators=(',', ':'), ensure_ascii=False
6. Strings: leading/trailing whitespace stripped (Pydantic already does this on input,
   but defensive strip here too at the leaf level)
7. None preserved as null
8. Nested dicts/lists recurse the same way
"""
from __future__ import annotations
import hashlib
import json
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Any
from uuid import UUID


GENESIS_HASH = "0" * 64

# The fields in CanonicalEvent that contribute to payload_hash, in order.
HASH_FIELDS: tuple[str, ...] = (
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
    """Format datetime as ISO 8601 with 6-digit microseconds and 'Z' suffix. UTC enforced."""
    if dt.tzinfo is None:
        raise ValueError("timestamp must be timezone-aware")
    dt_utc = dt.astimezone(timezone.utc)
    # strftime %f gives 6-digit microseconds; replace +00:00 with Z
    return dt_utc.strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"


def _canon(value: Any) -> Any:
    """Recursively canonicalize a value for JSON serialization."""
    if value is None:
        return None
    if isinstance(value, bool):
        return value  # must come before int check (bool is subclass of int)
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, Decimal):
        return str(value.normalize())
    if isinstance(value, datetime):
        return _format_timestamp(value)
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        return {str(k): _canon(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_canon(v) for v in value]
    raise TypeError(f"un-canonicalizable type for hash input: {type(value).__name__}")


def canonical_json(obj: Any) -> str:
    """Serialize an object to canonical JSON: sorted keys, no whitespace, UTF-8."""
    canon = _canon(obj)
    return json.dumps(canon, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def compute_payload_hash(event: Any) -> str:
    """
    Compute SHA-256 payload hash from a CanonicalEvent (or dict with the right keys).

    Accepts either a Pydantic model or a dict. Extracts only HASH_FIELDS in order.
    """
    if hasattr(event, "model_dump"):
        data = event.model_dump()
    elif isinstance(event, dict):
        data = event
    else:
        raise TypeError(f"event must be Pydantic model or dict, got {type(event)}")

    payload = {field: data.get(field) for field in HASH_FIELDS}
    canonical = canonical_json(payload)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def compute_chain_hash(prev_hash: str, payload_hash: str) -> str:
    """Compute chain hash by linking previous hash to current payload hash."""
    if len(prev_hash) != 64 or len(payload_hash) != 64:
        raise ValueError("hashes must be 64 hex chars (SHA-256)")
    concat = prev_hash + payload_hash
    return hashlib.sha256(concat.encode("utf-8")).hexdigest()


def verify_chain_link(prev_hash: str, payload_hash: str, expected_chain_hash: str) -> bool:
    """Layer 2 verification — does (prev_hash || payload_hash) hash to expected_chain_hash?"""
    return compute_chain_hash(prev_hash, payload_hash) == expected_chain_hash


def verify_content_hash(event: Any, expected_payload_hash: str) -> bool:
    """Layer 1 verification — does recomputing payload_hash match the stored one?"""
    return compute_payload_hash(event) == expected_payload_hash
