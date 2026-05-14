"""AnchorBackend protocol — the pluggable on-chain anchor contract.

Every backend (Fabric, Hedera, Ethereum L2) implements this protocol.
The ingester calls write_hash after a successful PG insert (dual-write) and
verify during Layer 3 verification.

Trust model:
- write_hash MUST be idempotent on (event_id, tenant_id). Repeating it must
  return the existing receipt, not error.
- verify MUST NOT trust local state — it queries the backend's source of truth
  (chain state, mirror node, log filter) and returns what's actually anchored.
- All backends emit AnchorReceipt with a consensus_timestamp from the chain,
  not local wall-clock time.
"""
from __future__ import annotations
from typing import Protocol, runtime_checkable

from services.ingester.app.models.anchor import (
    AnchorHead,
    AnchorReceipt,
    AnchorRecord,
    AnchorVerification,
)


class AnchorBackendError(Exception):
    """Base for all anchor backend failures."""


class AnchorBackendUnavailable(AnchorBackendError):
    """The backend is unreachable. Caller should queue for retry."""


class AnchorBackendIntegrityError(AnchorBackendError):
    """The backend has a state inconsistent with what we expected (e.g.,
    prev_hash mismatch). Surfaces tampering at the anchor layer."""


@runtime_checkable
class AnchorBackend(Protocol):
    """Protocol every anchor backend implements."""

    @property
    def name(self) -> str:
        """Backend identifier: 'fabric' | 'hedera' | 'ethl2' | 'none'."""
        ...

    async def write_hash(
        self,
        event_id: str,
        payload_hash: str,
        prev_hash: str,
        tenant_id: str,
    ) -> AnchorReceipt:
        """
        Anchor a payload hash on-chain. Idempotent on event_id.

        Raises:
            AnchorBackendUnavailable: backend unreachable, caller should retry
            AnchorBackendIntegrityError: chain head doesn't match prev_hash
        """
        ...

    async def get_hash(self, event_id: str, tenant_id: str) -> AnchorRecord | None:
        """Retrieve the anchored record for (tenant_id, event_id), or None if not anchored.

        tenant_id is required because tenant-scoped backends (e.g. Fabric) use it
        as part of the composite key. Backends that don't need it (e.g. EthL2)
        may ignore the parameter.
        """
        ...

    async def get_head(self, tenant_id: str) -> AnchorHead:
        """Get the current chain head for a tenant. Genesis: all zeros."""
        ...

    async def verify(
        self, event_id: str, expected_hash: str, tenant_id: str
    ) -> AnchorVerification:
        """
        Independently verify that the anchored hash matches expected_hash.
        Does NOT trust internal state — queries the backend afresh.

        tenant_id is required for tenant-scoped backends (see get_hash).
        """
        ...

    async def healthcheck(self) -> bool:
        """Quick liveness check for /health endpoint."""
        ...
