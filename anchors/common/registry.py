"""Anchor backend registry / factory."""
from __future__ import annotations
import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .interface import AnchorBackend

logger = logging.getLogger(__name__)


def get_anchor_backend(name: str) -> "AnchorBackend":
    """
    Resolve an anchor backend name to an instance.

    Lazy-imports the backend module so unselected backends don't need their
    deps installed.

    Raises:
        ValueError: unknown backend name
        ImportError: backend deps not installed
    """
    name = (name or "none").lower()
    if name == "none":
        from .null import NullAnchor
        return NullAnchor()
    if name == "fabric":
        from anchors.fabric.adapter import FabricAnchor
        from services.ingester.app.config import get_settings
        s = get_settings()
        return FabricAnchor(
            firefly_url=s.fabric_firefly_url,
            namespace=s.fabric_firefly_namespace,
            channel=s.fabric_channel,
            chaincode=s.fabric_chaincode,
            timeout_seconds=s.fabric_request_timeout_seconds,
        )
    if name == "hedera":
        raise NotImplementedError("hedera anchor backend not yet implemented (Phase 4)")
    if name == "ethl2":
        raise NotImplementedError("ethl2 anchor backend not yet implemented (Phase 4)")
    raise ValueError(f"unknown anchor backend: {name!r}")
