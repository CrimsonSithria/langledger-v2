"""Integration test that exercises the anchor dual-write path.

NullAnchor skips the AnchorRecord insert entirely, so it can't catch
schema-column-name bugs. This test plugs in a stub AnchorBackend that
DOES go through the insert path, against real Postgres, to lock in that
the column kwargs match the schema.
"""
from __future__ import annotations
import uuid
from datetime import datetime, timezone

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from anchors.common.interface import AnchorBackend
from services.ingester.app.db import get_session
from services.ingester.app.db.schema import AnchorRecord
from services.ingester.app.main import create_app
from services.ingester.app.models.anchor import (
    AnchorHead,
    AnchorReceipt,
    AnchorRecord as AnchorRecordModel,
    AnchorVerification,
)


class StubAnchor:
    """Pretend Fabric backend: succeeds + returns a deterministic receipt."""

    @property
    def name(self) -> str:
        return "fabric"

    async def write_hash(
        self, event_id: str, payload_hash: str, prev_hash: str, tenant_id: str
    ) -> AnchorReceipt:
        return AnchorReceipt(
            backend="fabric",
            transaction_id=f"tx-{event_id[:8]}",
            block_number=None,
            sequence_number=0,
            consensus_timestamp=datetime(2026, 5, 15, 12, 0, 0, tzinfo=timezone.utc),
            gas_cost_wei=None,
        )

    async def get_hash(self, event_id: str, tenant_id: str) -> AnchorRecordModel | None:
        return None

    async def get_head(self, tenant_id: str) -> AnchorHead:
        return AnchorHead(
            tenant_id=tenant_id,
            event_id=None,
            payload_hash="0" * 64,
            chain_index=0,
            last_updated=datetime.now(timezone.utc),
        )

    async def verify(
        self, event_id: str, expected_hash: str, tenant_id: str
    ) -> AnchorVerification:
        return AnchorVerification(
            found=True,
            stored_hash=expected_hash,
            expected_hash=expected_hash,
            match=True,
            backend="fabric",
        )

    async def healthcheck(self) -> bool:
        return True


# Sanity: the stub satisfies the Protocol.
assert isinstance(StubAnchor(), AnchorBackend)


@pytest_asyncio.fixture
async def app_with_stub(db_session):
    application = create_app()

    async def _override_get_session():
        yield db_session

    application.dependency_overrides[get_session] = _override_get_session
    application.state.anchor = StubAnchor()
    if hasattr(application.state, "limiter"):
        application.state.limiter.reset()
    return application


@pytest_asyncio.fixture
async def client_with_stub(app_with_stub):
    transport = ASGITransport(app=app_with_stub)
    # Inject the dev-bypass API key so the auth middleware accepts ingest
    # calls in this test fixture (parallel to the main `client` fixture).
    headers = {"x-langledger-api-key": "ll-dev-change-me"}
    async with AsyncClient(transport=transport, base_url="http://test", headers=headers) as ac:
        yield ac


def _event(tenant: str) -> dict:
    return {
        "trace_id": f"trace-{uuid.uuid4().hex[:12]}",
        "span_id": f"span-{uuid.uuid4().hex[:8]}",
        "event_type": "llm_call",
        "timestamp": "2026-05-15T12:00:00.000000Z",
        "tenant_id": tenant,
        "input_payload": {"q": "hi"},
        "output_payload": {"a": "hello"},
        "metadata": {},
    }


@pytest.mark.asyncio
async def test_anchor_dual_write_persists_anchor_record(
    client_with_stub, db_session
):
    """Ingest one event with a non-Null anchor active: confirm the
    AnchorRecord row gets inserted with all the right columns.

    Catches regressions like passing payload_hash= instead of anchored_hash=,
    or forgetting NOT NULL columns like status.
    """
    tenant = f"t-{uuid.uuid4().hex[:8]}"
    payload = _event(tenant)
    r = await client_with_stub.post("/v1/events", json=payload)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["anchor_pending"] is False  # stub succeeds, no retry needed

    # Confirm AnchorRecord row exists with the expected shape
    stmt = select(AnchorRecord).where(AnchorRecord.event_id == body["event_id"])
    result = await db_session.execute(stmt)
    row = result.scalar_one()
    assert row.backend == "fabric"
    assert row.anchored_hash == body["payload_hash"]
    assert row.status == "confirmed"
    assert row.anchored_at == datetime(2026, 5, 15, 12, 0, 0, tzinfo=timezone.utc)
    assert row.transaction_id.startswith("tx-")
    assert row.retry_count == 0


@pytest.mark.asyncio
async def test_verify_layer_3_with_stub_anchor(client_with_stub):
    """With a non-Null anchor, verify must include Layer 3 and is_valid
    must be anchor-authoritative."""
    tenant = f"t-{uuid.uuid4().hex[:8]}"
    r = await client_with_stub.post("/v1/events", json=_event(tenant))
    assert r.status_code == 201
    event_id = r.json()["event_id"]

    v = await client_with_stub.get(f"/v1/verify/{event_id}")
    assert v.status_code == 200
    body = v.json()
    assert body["dev_mode"] is False
    assert body["anchor_backend"] == "fabric"
    assert body["layer_3_anchor"] is not None
    assert body["layer_3_anchor"]["valid"] is True
    assert body["is_valid"] is True  # L1 AND L2 AND L3
