"""API key authentication for the ingester.

Raw keys look like ``ll_live_<64 hex chars>``. Only the SHA-256 hex digest of
the raw key is persisted in `api_keys.key_hash`. The raw value is returned to
the caller exactly once at creation time.

Authentication flow (see `require_api_key`):
1. Read the ``x-langledger-api-key`` header.
2. Hash it and look up in `api_keys`. Reject if missing / inactive / expired.
3. Best-effort update `last_used_at`.
4. Return an `ApiKeyContext`.

A dev-mode escape hatch (``langledger_env=="development"`` + the legacy
``langledger_api_key`` value) bypasses DB lookup and returns a sentinel
context flagged with ``is_dev_bypass=True`` — callers must NOT use that
context to override the request body's tenant_id (existing tests depend
on per-test tenants).
"""
from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timezone
from typing import Optional

import structlog
from fastapi import Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from .config import get_settings
from .db import get_session
from .db.schema import ApiKey

logger = structlog.get_logger("langledger.auth")

API_KEY_HEADER = "x-langledger-api-key"
ADMIN_SECRET_HEADER = "x-admin-secret"
API_KEY_PREFIX = "ll_live_"


class ApiKeyContext(BaseModel):
    """Authenticated caller context. Returned by `require_api_key`."""

    tenant_id: str
    scopes: dict = Field(default_factory=lambda: {"ingest": True, "read": True})
    is_dev_bypass: bool = False
    api_key_id: Optional[str] = None


def hash_api_key(raw: str) -> str:
    """SHA-256 hex digest of the raw API key."""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def generate_api_key() -> tuple[str, str]:
    """Generate a new API key. Returns (raw_key, key_hash).

    The raw key is shown to the caller exactly once at creation; only the
    hash is persisted. Format: ``ll_live_<64 hex chars>`` (32 bytes of entropy).
    """
    raw = API_KEY_PREFIX + secrets.token_hex(32)
    return raw, hash_api_key(raw)


async def verify_api_key(session: AsyncSession, raw_key: str) -> ApiKey | None:
    """Look up an API key by hash. Returns the row if active and not expired.

    Updates `last_used_at` best-effort (failures are swallowed — auth must
    not fail just because a touch UPDATE racing other writers blew up).
    """
    key_hash = hash_api_key(raw_key)
    stmt = select(ApiKey).where(ApiKey.key_hash == key_hash)
    result = await session.execute(stmt)
    row = result.scalar_one_or_none()
    if row is None:
        return None
    if not row.is_active:
        return None
    if row.expires_at is not None:
        now = datetime.now(timezone.utc)
        exp = row.expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        if exp <= now:
            return None
    # Best-effort touch — never block auth on this.
    try:
        await session.execute(
            update(ApiKey)
            .where(ApiKey.id == row.id)
            .values(last_used_at=datetime.now(timezone.utc))
        )
    except Exception:
        logger.warning("api_key.last_used_update_failed", api_key_id=str(row.id))
    return row


async def require_api_key(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> ApiKeyContext:
    """FastAPI dependency that enforces a valid API key on the request.

    Returns an `ApiKeyContext`. Raises 401 on missing / invalid / inactive /
    expired keys.
    """
    raw = request.headers.get(API_KEY_HEADER)
    if not raw:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"error": "missing_api_key", "header": API_KEY_HEADER},
        )

    settings = get_settings()
    # Dev-mode bypass: legacy single-key workflows.
    if (
        settings.langledger_env == "development"
        and raw == settings.langledger_api_key
    ):
        return ApiKeyContext(
            tenant_id="default",
            scopes={"ingest": True, "read": True},
            is_dev_bypass=True,
        )

    row = await verify_api_key(session, raw)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"error": "invalid_api_key"},
        )
    return ApiKeyContext(
        tenant_id=row.tenant_id,
        scopes=row.scope or {"ingest": True, "read": True},
        is_dev_bypass=False,
        api_key_id=str(row.id),
    )


async def get_api_key_context(
    ctx: ApiKeyContext = Depends(require_api_key),
) -> ApiKeyContext:
    """Alias dependency: same as `require_api_key`, kept for readability."""
    return ctx


def require_admin_secret(request: Request) -> None:
    """Reject the request unless the admin secret header matches settings.

    A missing or empty `langledger_admin_secret` is treated as "admin
    endpoints disabled" — never allow access in that case.
    """
    settings = get_settings()
    expected = settings.langledger_admin_secret
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"error": "admin_disabled", "hint": "langledger_admin_secret unset"},
        )
    provided = request.headers.get(ADMIN_SECRET_HEADER)
    if not provided or not secrets.compare_digest(provided, expected):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"error": "invalid_admin_secret"},
        )
