"""Unit tests for FabricAnchor — stubs FireFly HTTP API with respx."""
from __future__ import annotations

import httpx
import pytest
import respx
from httpx import Response

from anchors.common.interface import (
    AnchorBackendIntegrityError,
    AnchorBackendUnavailable,
)
from anchors.fabric.adapter import FabricAnchor

BASE = "http://localhost:5000"
INVOKE_STORE = f"{BASE}/api/v1/namespaces/default/apis/langledger-cc/invoke/StoreHash"
QUERY_HASH = f"{BASE}/api/v1/namespaces/default/apis/langledger-cc/query/GetHash"
QUERY_HEAD = f"{BASE}/api/v1/namespaces/default/apis/langledger-cc/query/GetChainHead"
QUERY_VERIFY = f"{BASE}/api/v1/namespaces/default/apis/langledger-cc/query/VerifyHash"
STATUS_URL = f"{BASE}/api/v1/status"


@pytest.fixture
def adapter() -> FabricAnchor:
    return FabricAnchor(firefly_url=BASE)


@pytest.mark.asyncio
@respx.mock
async def test_write_hash_happy_path(adapter: FabricAnchor) -> None:
    respx.post(INVOKE_STORE).mock(
        return_value=Response(
            200,
            json={
                "id": "tx-abc123",
                "output": {
                    "event_id": "ev-1",
                    "tenant_id": "default",
                    "payload_hash": "a" * 64,
                    "prev_hash": "0" * 64,
                    "chain_index": 0,
                    "timestamp": "2026-05-15T12:00:00.000000Z",
                    "tx_id": "tx-abc123",
                },
            },
        )
    )
    receipt = await adapter.write_hash("ev-1", "a" * 64, "0" * 64, "default")
    assert receipt.backend == "fabric"
    assert receipt.transaction_id == "tx-abc123"
    assert receipt.sequence_number == 0
    assert receipt.consensus_timestamp.year == 2026


@pytest.mark.asyncio
@respx.mock
async def test_write_hash_5xx_raises_unavailable(adapter: FabricAnchor) -> None:
    respx.post(INVOKE_STORE).mock(return_value=Response(503, text="upstream down"))
    with pytest.raises(AnchorBackendUnavailable):
        await adapter.write_hash("ev-1", "a" * 64, "0" * 64, "default")


@pytest.mark.asyncio
@respx.mock
async def test_write_hash_connect_error_raises_unavailable(adapter: FabricAnchor) -> None:
    respx.post(INVOKE_STORE).mock(side_effect=httpx.ConnectError("connect failed"))
    with pytest.raises(AnchorBackendUnavailable):
        await adapter.write_hash("ev-1", "a" * 64, "0" * 64, "default")


@pytest.mark.asyncio
@respx.mock
async def test_write_hash_integrity_violation_raises(adapter: FabricAnchor) -> None:
    respx.post(INVOKE_STORE).mock(
        return_value=Response(
            400,
            json={"error": "integrity violation: prev_hash mismatch"},
        )
    )
    with pytest.raises(AnchorBackendIntegrityError):
        await adapter.write_hash("ev-1", "a" * 64, "b" * 64, "default")


@pytest.mark.asyncio
@respx.mock
async def test_query_hash_not_found_returns_none(adapter: FabricAnchor) -> None:
    respx.post(QUERY_HASH).mock(return_value=Response(404, text="not found"))
    record = await adapter.get_hash("ev-missing", "default")
    assert record is None


@pytest.mark.asyncio
@respx.mock
async def test_query_hash_returns_record(adapter: FabricAnchor) -> None:
    respx.post(QUERY_HASH).mock(
        return_value=Response(
            200,
            json={
                "output": {
                    "event_id": "ev-1",
                    "tenant_id": "default",
                    "payload_hash": "a" * 64,
                    "prev_hash": "0" * 64,
                    "chain_index": 0,
                    "timestamp": "2026-05-15T12:00:00.000000Z",
                    "tx_id": "tx-abc123",
                }
            },
        )
    )
    record = await adapter.get_hash("ev-1", "default")
    assert record is not None
    assert record.event_id == "ev-1"
    assert record.payload_hash == "a" * 64
    assert record.tenant_id == "default"
    assert record.receipt.backend == "fabric"
    assert record.receipt.transaction_id == "tx-abc123"


@pytest.mark.asyncio
@respx.mock
async def test_verify_with_tenant_match_true(adapter: FabricAnchor) -> None:
    respx.post(QUERY_VERIFY).mock(
        return_value=Response(
            200,
            json={
                "output": {
                    "found": True,
                    "match": True,
                    "stored_hash": "a" * 64,
                    "expected": "a" * 64,
                }
            },
        )
    )
    v = await adapter.verify("ev-1", "a" * 64, "default")
    assert v.found is True
    assert v.match is True
    assert v.stored_hash == "a" * 64
    assert v.backend == "fabric"


@pytest.mark.asyncio
@respx.mock
async def test_verify_with_tenant_match_false(adapter: FabricAnchor) -> None:
    respx.post(QUERY_VERIFY).mock(
        return_value=Response(
            200,
            json={
                "output": {
                    "found": True,
                    "match": False,
                    "stored_hash": "a" * 64,
                    "expected": "b" * 64,
                }
            },
        )
    )
    v = await adapter.verify("ev-1", "b" * 64, "default")
    assert v.found is True
    assert v.match is False
    assert v.stored_hash == "a" * 64


@pytest.mark.asyncio
@respx.mock
async def test_get_head_genesis_when_not_found(adapter: FabricAnchor) -> None:
    respx.post(QUERY_HEAD).mock(return_value=Response(404, text="no head"))
    head = await adapter.get_head("default")
    assert head.tenant_id == "default"
    assert head.event_id is None
    assert head.payload_hash == "0" * 64
    assert head.chain_index == 0


@pytest.mark.asyncio
@respx.mock
async def test_verify_propagates_unavailable_not_silent_match_false(adapter: FabricAnchor) -> None:
    """SECURITY: FireFly being down must NOT be reported as match=False —
    that would let a tampered event pass Layer 3 verification during an outage."""
    from anchors.common.interface import AnchorBackendUnavailable
    respx.post(QUERY_VERIFY).mock(side_effect=httpx.ConnectError("firefly down"))
    with pytest.raises(AnchorBackendUnavailable):
        await adapter.verify("ev-1", "a" * 64, "default")


@pytest.mark.asyncio
@respx.mock
async def test_get_head_propagates_unavailable_not_silent_genesis(adapter: FabricAnchor) -> None:
    """SECURITY: FireFly being down must NOT be reported as genesis state —
    that would send wrong prev_hash on the next write_hash and cause
    integrity-violation after retry."""
    from anchors.common.interface import AnchorBackendUnavailable
    respx.post(QUERY_HEAD).mock(side_effect=httpx.ConnectError("firefly down"))
    with pytest.raises(AnchorBackendUnavailable):
        await adapter.get_head("default")


@pytest.mark.asyncio
@respx.mock
async def test_healthcheck_ok(adapter: FabricAnchor) -> None:
    respx.get(STATUS_URL).mock(return_value=Response(200, json={"status": "ok"}))
    assert await adapter.healthcheck() is True


@pytest.mark.asyncio
@respx.mock
async def test_healthcheck_fails_on_unreachable(adapter: FabricAnchor) -> None:
    respx.get(STATUS_URL).mock(side_effect=httpx.ConnectError("unreachable"))
    assert await adapter.healthcheck() is False
