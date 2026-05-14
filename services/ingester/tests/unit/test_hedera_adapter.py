"""Tests for the Hedera anchor adapter -- mirror-node verification path mocked
with respx, SDK submit path mocked with unittest.mock."""
from __future__ import annotations

import base64
import json
from unittest.mock import MagicMock, patch

import httpx
import pytest
import respx

# Skip the whole module if neither hiero-sdk-python nor hedera-sdk-python is
# installed. The adapter prefers hiero-sdk-python (the current maintained name).
_sdk = None
for _name in ("hiero_sdk_python", "hedera_sdk_python"):
    try:
        _sdk = __import__(_name)
        break
    except ImportError:
        continue
if _sdk is None:
    pytest.skip("No Hedera SDK installed", allow_module_level=True)


MIRROR_URL = "https://testnet.mirrornode.hedera.com"


def _make_anchor():
    """Build a HederaAnchor with the SDK client fully mocked out.

    The adapter imports the SDK symbols at module load time, so we patch the
    references on the adapter module itself.
    """
    with patch("anchors.hedera.adapter.Client") as MockClient, \
         patch("anchors.hedera.adapter.AccountId") as MockAccountId, \
         patch("anchors.hedera.adapter.PrivateKey") as MockKey, \
         patch("anchors.hedera.adapter.TopicId") as MockTopicId:
        MockClient.for_testnet = MagicMock(return_value=MagicMock())
        MockClient.for_mainnet = MagicMock(return_value=MagicMock())
        MockClient.for_previewnet = MagicMock(return_value=MagicMock())
        MockAccountId.from_string = MagicMock()
        MockKey.from_string = MagicMock()
        MockTopicId.from_string = MagicMock()
        from anchors.hedera.adapter import HederaAnchor
        return HederaAnchor(
            network="testnet",
            operator_id="0.0.1234",
            operator_key="302e02010030050603...",
            topic_id="0.0.5678",
            mirror_node_url=MIRROR_URL,
        )


@pytest.mark.asyncio
@respx.mock
async def test_verify_not_found_returns_false():
    adapter = _make_anchor()
    respx.get(f"{MIRROR_URL}/api/v1/topics/0.0.5678/messages").mock(
        return_value=httpx.Response(200, json={"messages": []})
    )
    v = await adapter.verify("ev-x", "a" * 64, "default")
    assert v.found is False
    assert v.match is False
    await adapter.aclose()


@pytest.mark.asyncio
@respx.mock
async def test_verify_match_true():
    adapter = _make_anchor()
    payload = json.dumps({
        "event_id": "ev-1",
        "tenant_id": "default",
        "payload_hash": "a" * 64,
        "prev_hash": "0" * 64,
        "ts": "2026-05-15T12:00:00.000000Z",
    }, sort_keys=True, separators=(",", ":")).encode()
    respx.get(f"{MIRROR_URL}/api/v1/topics/0.0.5678/messages").mock(
        return_value=httpx.Response(200, json={"messages": [{
            "message": base64.b64encode(payload).decode(),
            "sequence_number": 42,
            "consensus_timestamp": "1747396800.000000000",
        }]})
    )
    v = await adapter.verify("ev-1", "a" * 64, "default")
    assert v.found is True
    assert v.match is True
    assert v.stored_hash == "a" * 64
    await adapter.aclose()


@pytest.mark.asyncio
@respx.mock
async def test_verify_mismatch_returns_false_match():
    adapter = _make_anchor()
    payload = json.dumps({
        "event_id": "ev-2",
        "tenant_id": "default",
        "payload_hash": "b" * 64,
        "prev_hash": "0" * 64,
        "ts": "2026-05-15T12:00:00.000000Z",
    }, sort_keys=True, separators=(",", ":")).encode()
    respx.get(f"{MIRROR_URL}/api/v1/topics/0.0.5678/messages").mock(
        return_value=httpx.Response(200, json={"messages": [{
            "message": base64.b64encode(payload).decode(),
            "sequence_number": 43,
            "consensus_timestamp": "1747396801.000000000",
        }]})
    )
    v = await adapter.verify("ev-2", "a" * 64, "default")
    assert v.found is True
    assert v.match is False
    assert v.stored_hash == "b" * 64
    await adapter.aclose()


@pytest.mark.asyncio
@respx.mock
async def test_mirror_5xx_raises_unavailable():
    from anchors.common.interface import AnchorBackendUnavailable
    adapter = _make_anchor()
    respx.get(f"{MIRROR_URL}/api/v1/topics/0.0.5678/messages").mock(
        return_value=httpx.Response(503, text="bad gateway")
    )
    with pytest.raises(AnchorBackendUnavailable):
        await adapter.verify("ev-x", "a" * 64, "default")
    await adapter.aclose()


@pytest.mark.asyncio
@respx.mock
async def test_get_head_empty_returns_genesis():
    adapter = _make_anchor()
    respx.get(f"{MIRROR_URL}/api/v1/topics/0.0.5678/messages").mock(
        return_value=httpx.Response(200, json={"messages": []})
    )
    head = await adapter.get_head("default")
    assert head.chain_index == 0
    assert head.payload_hash == "0" * 64
    assert head.event_id is None
    await adapter.aclose()


@pytest.mark.asyncio
@respx.mock
async def test_get_head_returns_top_message():
    adapter = _make_anchor()
    payload = json.dumps({
        "event_id": "ev-top",
        "tenant_id": "default",
        "payload_hash": "c" * 64,
        "prev_hash": "b" * 64,
        "ts": "2026-05-15T12:00:00.000000Z",
    }, sort_keys=True, separators=(",", ":")).encode()
    respx.get(f"{MIRROR_URL}/api/v1/topics/0.0.5678/messages").mock(
        return_value=httpx.Response(200, json={"messages": [{
            "message": base64.b64encode(payload).decode(),
            "sequence_number": 99,
            "consensus_timestamp": "1747396900.000000000",
        }]})
    )
    head = await adapter.get_head("default")
    assert head.chain_index == 99
    assert head.payload_hash == "c" * 64
    assert head.event_id == "ev-top"
    await adapter.aclose()


@pytest.mark.asyncio
@respx.mock
async def test_healthcheck_ok():
    adapter = _make_anchor()
    respx.get(f"{MIRROR_URL}/api/v1/network/nodes").mock(
        return_value=httpx.Response(200, json={"nodes": []})
    )
    assert await adapter.healthcheck() is True
    await adapter.aclose()


@pytest.mark.asyncio
@respx.mock
async def test_healthcheck_fails_on_unreachable():
    adapter = _make_anchor()
    respx.get(f"{MIRROR_URL}/api/v1/network/nodes").mock(side_effect=httpx.ConnectError("nope"))
    assert await adapter.healthcheck() is False
    await adapter.aclose()
