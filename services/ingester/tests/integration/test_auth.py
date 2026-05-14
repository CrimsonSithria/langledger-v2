"""Integration tests for API key authentication."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from httpx import ASGITransport, AsyncClient

from services.ingester.app.auth import generate_api_key
from services.ingester.app.config import get_settings
from services.ingester.app.db.schema import ApiKey


def make_event(
    trace_id: str | None = None,
    span_id: str | None = None,
    tenant_id: str | None = None,
    event_type: str = "llm_call",
) -> dict:
    return {
        "trace_id": trace_id or f"trace-{uuid.uuid4().hex[:12]}",
        "span_id": span_id or f"span-{uuid.uuid4().hex[:8]}",
        "event_type": event_type,
        "timestamp": "2026-05-15T12:00:00.000000Z",
        "model_name": "test-model",
        "tenant_id": tenant_id or f"t-{uuid.uuid4().hex[:8]}",
        "input_payload": {"prompt": "hi"},
        "output_payload": {"completion": "hello"},
        "metadata": {},
    }


async def _unauth_client(app):
    """A fresh AsyncClient with NO default auth header — for negative tests."""
    transport = ASGITransport(app=app)
    return AsyncClient(transport=transport, base_url="http://test")


@pytest.mark.asyncio
async def test_no_header_returns_401(app):
    async with await _unauth_client(app) as ac:
        r = await ac.post("/v1/events", json=make_event())
    assert r.status_code == 401, r.text
    body = r.json()
    # error envelope is wrapped — accept either nested or flat
    detail = body.get("detail") or body
    assert "missing_api_key" in str(detail)


@pytest.mark.asyncio
async def test_invalid_key_returns_401(app):
    async with await _unauth_client(app) as ac:
        r = await ac.post(
            "/v1/events",
            json=make_event(),
            headers={"x-langledger-api-key": "ll_live_definitely_not_real"},
        )
    assert r.status_code == 401, r.text
    assert "invalid_api_key" in str(r.json())


@pytest.mark.asyncio
async def test_inactive_key_returns_401(app, db_session):
    raw, key_hash = generate_api_key()
    row = ApiKey(
        tenant_id="acme",
        key_hash=key_hash,
        name="inactive-test",
        is_active=False,
    )
    db_session.add(row)
    await db_session.flush()

    async with await _unauth_client(app) as ac:
        r = await ac.post(
            "/v1/events",
            json=make_event(),
            headers={"x-langledger-api-key": raw},
        )
    assert r.status_code == 401, r.text


@pytest.mark.asyncio
async def test_expired_key_returns_401(app, db_session):
    raw, key_hash = generate_api_key()
    row = ApiKey(
        tenant_id="acme",
        key_hash=key_hash,
        name="expired-test",
        is_active=True,
        expires_at=datetime.now(timezone.utc) - timedelta(days=1),
    )
    db_session.add(row)
    await db_session.flush()

    async with await _unauth_client(app) as ac:
        r = await ac.post(
            "/v1/events",
            json=make_event(),
            headers={"x-langledger-api-key": raw},
        )
    assert r.status_code == 401, r.text


@pytest.mark.asyncio
async def test_valid_key_allows_ingest(app, db_session):
    raw, key_hash = generate_api_key()
    row = ApiKey(
        tenant_id="acme",
        key_hash=key_hash,
        name="valid-test",
        is_active=True,
    )
    db_session.add(row)
    await db_session.flush()

    async with await _unauth_client(app) as ac:
        r = await ac.post(
            "/v1/events",
            json=make_event(),
            headers={"x-langledger-api-key": raw},
        )
    assert r.status_code == 201, r.text


@pytest.mark.asyncio
async def test_api_key_tenant_id_overrides_body(app, db_session):
    raw, key_hash = generate_api_key()
    row = ApiKey(
        tenant_id="acme-override",
        key_hash=key_hash,
        name="tenant-override-test",
        is_active=True,
    )
    db_session.add(row)
    await db_session.flush()

    payload = make_event(tenant_id="attacker-tenant")
    async with await _unauth_client(app) as ac:
        r = await ac.post(
            "/v1/events",
            json=payload,
            headers={"x-langledger-api-key": raw},
        )
    assert r.status_code == 201, r.text
    event_id = r.json()["event_id"]

    async with await _unauth_client(app) as ac:
        r2 = await ac.get(
            f"/v1/events/{event_id}",
            headers={"x-langledger-api-key": raw},
        )
    # GET endpoints are not auth-gated yet but accept the header
    assert r2.status_code == 200, r2.text
    assert r2.json()["tenant_id"] == "acme-override"


@pytest.mark.asyncio
async def test_dev_mode_legacy_key_bypass(app):
    """In development env, the legacy langledger_api_key bypasses DB lookup."""
    settings = get_settings()
    assert settings.langledger_env == "development"

    async with await _unauth_client(app) as ac:
        r = await ac.post(
            "/v1/events",
            json=make_event(),
            headers={"x-langledger-api-key": settings.langledger_api_key},
        )
    assert r.status_code == 201, r.text


@pytest.mark.asyncio
async def test_admin_create_key_then_use_it(app, monkeypatch):
    """Use the admin endpoint to mint a real key, then ingest with it."""
    # The settings singleton is lru-cached; mutate it directly.
    settings = get_settings()
    monkeypatch.setattr(settings, "langledger_admin_secret", "test-admin-secret")

    async with await _unauth_client(app) as ac:
        r = await ac.post(
            "/v1/admin/api-keys",
            json={"tenant_id": "minted-tenant", "name": "minted"},
            headers={"x-admin-secret": "test-admin-secret"},
        )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["api_key"].startswith("ll_live_")
    raw = body["api_key"]

    async with await _unauth_client(app) as ac:
        r2 = await ac.post(
            "/v1/events",
            json=make_event(),
            headers={"x-langledger-api-key": raw},
        )
    assert r2.status_code == 201, r2.text


@pytest.mark.asyncio
async def test_admin_endpoint_rejects_wrong_secret(app, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "langledger_admin_secret", "the-real-secret")

    async with await _unauth_client(app) as ac:
        r = await ac.post(
            "/v1/admin/api-keys",
            json={"tenant_id": "x"},
            headers={"x-admin-secret": "wrong"},
        )
    assert r.status_code == 403, r.text

    # And missing secret header entirely
    async with await _unauth_client(app) as ac:
        r2 = await ac.post(
            "/v1/admin/api-keys",
            json={"tenant_id": "x"},
        )
    assert r2.status_code == 403, r2.text
