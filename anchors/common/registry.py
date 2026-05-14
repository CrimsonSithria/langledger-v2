"""Anchor backend registry / factory."""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .interface import AnchorBackend

logger = logging.getLogger(__name__)


def get_anchor_backend(name: str) -> AnchorBackend:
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
        from anchors.hedera.adapter import HederaAnchor
        from services.ingester.app.config import get_settings
        s = get_settings()
        return HederaAnchor(
            network=s.hedera_network,
            operator_id=s.hedera_operator_id,
            operator_key=s.hedera_operator_key,
            topic_id=s.hedera_topic_id,
            mirror_node_url=s.hedera_mirror_node,
        )
    if name == "ethl2":
        from anchors.ethl2.adapter import EthL2Anchor
        from services.ingester.app.config import get_settings
        s = get_settings()
        return EthL2Anchor(
            network=s.ethl2_network,
            rpc_url=s.ethl2_rpc_url,
            private_key=s.ethl2_private_key,
            contract_address=s.ethl2_contract_address,
            gas_limit=s.ethl2_gas_limit,
        )
    raise ValueError(f"unknown anchor backend: {name!r}")
