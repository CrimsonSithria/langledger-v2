"""NullAnchor — no-op backend for dev mode.

ingester runs against this when ANCHOR_BACKEND=none. The verify endpoint
returns layer_3_anchor=None and dev_mode=true.
"""
from __future__ import annotations
from datetime import datetime, timezone

from services.ingester.app.models.anchor import (
    AnchorHead,
    AnchorReceipt,
    AnchorRecord,
    AnchorVerification,
)


class NullAnchor:
    """No-op anchor backend. write_hash and get_hash always succeed/return None."""

    @property
    def name(self) -> str:
        return "none"

    async def write_hash(
        self,
        event_id: str,
        payload_hash: str,
        prev_hash: str,
        tenant_id: str,
    ) -> AnchorReceipt:
        return AnchorReceipt(
            backend="none",
            transaction_id="",
            consensus_timestamp=datetime.now(timezone.utc),
        )

    async def get_hash(self, event_id: str, tenant_id: str) -> AnchorRecord | None:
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
            found=False,
            stored_hash=None,
            expected_hash=expected_hash,
            match=False,
            backend="none",
        )

    async def healthcheck(self) -> bool:
        return True
