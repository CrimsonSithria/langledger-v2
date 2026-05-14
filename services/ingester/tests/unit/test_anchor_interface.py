"""Tests for the AnchorBackend protocol + NullAnchor."""
import pytest
from anchors.common.interface import AnchorBackend
from anchors.common.null import NullAnchor
from anchors.common.registry import get_anchor_backend


@pytest.mark.asyncio
async def test_null_satisfies_protocol():
    """NullAnchor structurally satisfies AnchorBackend."""
    backend = NullAnchor()
    assert isinstance(backend, AnchorBackend)
    assert backend.name == "none"


@pytest.mark.asyncio
async def test_null_write_returns_empty_receipt():
    backend = NullAnchor()
    receipt = await backend.write_hash("ev-1", "a"*64, "0"*64, "default")
    assert receipt.backend == "none"
    assert receipt.transaction_id == ""


@pytest.mark.asyncio
async def test_null_get_returns_none():
    backend = NullAnchor()
    assert await backend.get_hash("anything", "default") is None


@pytest.mark.asyncio
async def test_null_verify_returns_no_match():
    backend = NullAnchor()
    v = await backend.verify("ev-1", "a"*64, "default")
    assert v.match is False
    assert v.found is False


@pytest.mark.asyncio
async def test_registry_returns_null_for_none():
    backend = get_anchor_backend("none")
    assert backend.name == "none"


@pytest.mark.asyncio
async def test_registry_unknown_backend_raises():
    with pytest.raises(ValueError, match="unknown anchor backend"):
        get_anchor_backend("madeup")


@pytest.mark.asyncio
async def test_registry_hedera_not_implemented():
    with pytest.raises(NotImplementedError):
        get_anchor_backend("hedera")
