"""Admin router: API key management. Gated by `x-admin-secret`."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import generate_api_key, require_admin_secret
from ..db import get_session
from ..db.schema import ApiKey

router = APIRouter(prefix="/v1/admin", tags=["admin"])


class CreateApiKeyRequest(BaseModel):
    tenant_id: str = Field(min_length=1, max_length=64)
    name: Optional[str] = Field(default=None, max_length=200)
    scope: Optional[dict] = None
    expires_at: Optional[datetime] = None


class CreateApiKeyResponse(BaseModel):
    id: str
    tenant_id: str
    name: Optional[str]
    api_key: str = Field(
        description="Raw API key — shown ONCE at creation. Store it securely."
    )
    created_at: datetime
    expires_at: Optional[datetime]


@router.post(
    "/api-keys",
    status_code=status.HTTP_201_CREATED,
    response_model=CreateApiKeyResponse,
    dependencies=[Depends(require_admin_secret)],
)
async def create_api_key(
    body: CreateApiKeyRequest,
    session: AsyncSession = Depends(get_session),
) -> CreateApiKeyResponse:
    raw, key_hash = generate_api_key()
    row = ApiKey(
        tenant_id=body.tenant_id,
        key_hash=key_hash,
        name=body.name,
        is_active=True,
        scope=body.scope or {"ingest": True, "read": True},
        expires_at=body.expires_at,
    )
    session.add(row)
    await session.flush()
    return CreateApiKeyResponse(
        id=str(row.id),
        tenant_id=row.tenant_id,
        name=row.name,
        api_key=raw,
        created_at=row.created_at or datetime.utcnow(),
        expires_at=row.expires_at,
    )
