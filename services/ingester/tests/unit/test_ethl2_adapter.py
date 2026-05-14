"""EthL2 adapter unit tests with mocked Web3 client."""
from __future__ import annotations
from unittest.mock import MagicMock, patch
import pytest

pytest.importorskip("web3")


def _make_adapter():
    with patch("anchors.ethl2.adapter.Web3") as MockWeb3, \
         patch("anchors.ethl2.adapter.Account") as MockAccount:
        MockWeb3.to_checksum_address = MagicMock(side_effect=lambda a: a)
        MockWeb3.return_value = MagicMock()
        MockWeb3.HTTPProvider = MagicMock()
        MockAccount.from_key = MagicMock(return_value=MagicMock(address="0xabc"))
        from anchors.ethl2.adapter import EthL2Anchor
        return EthL2Anchor(
            network="base-sepolia",
            rpc_url="https://sepolia.base.org",
            private_key="0x" + "1" * 64,
            contract_address="0x" + "a" * 40,
        )


@pytest.mark.asyncio
async def test_adapter_name():
    a = _make_adapter()
    assert a.name == "ethl2"


@pytest.mark.asyncio
async def test_get_hash_missing_returns_none():
    a = _make_adapter()
    a._contract.functions.getRecord.return_value.call.return_value = (
        b"\x00" * 32, b"\x00" * 32, b"\x00" * 32, 0, 0, "0x0",
    )
    assert await a.get_hash("ev-nope", "t1") is None


@pytest.mark.asyncio
async def test_get_hash_present_returns_record():
    a = _make_adapter()
    payload = b"\x11" * 32
    prev = b"\x22" * 32
    tenant = b"\x33" * 32
    a._contract.functions.getRecord.return_value.call.return_value = (
        payload, prev, tenant, 1234, 1700000000, "0xwriter",
    )
    rec = await a.get_hash("ev-1", "t1")
    assert rec is not None
    assert rec.event_id == "ev-1"
    assert rec.payload_hash == payload.hex()
    assert rec.prev_hash == prev.hex()
    assert rec.tenant_id == "t1"
    assert rec.receipt.backend == "ethl2"
    assert rec.receipt.block_number == 1234


@pytest.mark.asyncio
async def test_verify_match_true():
    a = _make_adapter()
    a._contract.functions.verifyHash.return_value.call.return_value = (True, True)
    v = await a.verify("ev-1", "a" * 64, "t1")
    assert v.found is True
    assert v.match is True
    assert v.backend == "ethl2"


@pytest.mark.asyncio
async def test_verify_match_false():
    a = _make_adapter()
    a._contract.functions.verifyHash.return_value.call.return_value = (True, False)
    v = await a.verify("ev-1", "a" * 64, "t1")
    assert v.found is True
    assert v.match is False


@pytest.mark.asyncio
async def test_verify_not_found():
    a = _make_adapter()
    a._contract.functions.verifyHash.return_value.call.return_value = (False, False)
    v = await a.verify("ev-missing", "a" * 64, "t1")
    assert v.found is False
    assert v.match is False


@pytest.mark.asyncio
async def test_get_head_genesis():
    a = _make_adapter()
    a._contract.functions.getHead.return_value.call.return_value = (b"\x00" * 32, 0)
    head = await a.get_head("default")
    assert head.payload_hash == "0" * 64
    assert head.chain_index == 0
    assert head.tenant_id == "default"


@pytest.mark.asyncio
async def test_get_head_with_records():
    a = _make_adapter()
    h = b"\xaa" * 32
    a._contract.functions.getHead.return_value.call.return_value = (h, 7)
    head = await a.get_head("t1")
    assert head.payload_hash == h.hex()
    assert head.chain_index == 7


def test_keccak_helper_deterministic():
    from anchors.ethl2.adapter import _keccak
    a1 = _keccak("event-123")
    a2 = _keccak("event-123")
    b = _keccak("event-124")
    assert a1 == a2
    assert a1 != b
    assert len(a1) == 32


def test_bytes32_from_hex_roundtrip():
    from anchors.ethl2.adapter import _bytes32_from_hex
    s = "ab" * 32
    out = _bytes32_from_hex(s)
    assert len(out) == 32
    assert out.hex() == s
    # accepts 0x prefix
    assert _bytes32_from_hex("0x" + s) == out


def test_bytes32_from_hex_rejects_wrong_length():
    from anchors.ethl2.adapter import _bytes32_from_hex
    with pytest.raises(ValueError):
        _bytes32_from_hex("ab" * 10)


def test_requires_credentials():
    from anchors.ethl2.adapter import EthL2Anchor
    with pytest.raises(ValueError):
        EthL2Anchor(
            network="base-sepolia",
            rpc_url="",
            private_key="",
            contract_address="",
        )
