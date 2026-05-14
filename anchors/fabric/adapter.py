"""FabricAnchor — anchors LangLedger event hashes onto Hyperledger Fabric via FireFly.

The chaincode is in ./chaincode/main.go and exposes:
  - StoreHash(tenantID, eventID, payloadHash, prevHash) -> AuditRecord
  - GetHash(tenantID, eventID) -> AuditRecord
  - GetChainHead(tenantID) -> HeadState
  - VerifyHash(tenantID, eventID, expectedHash) -> {"found", "match", "stored_hash", "expected"}

This adapter is the Python-side AnchorBackend implementation.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any

import httpx

from anchors.common.interface import (
    AnchorBackendError,
    AnchorBackendIntegrityError,
    AnchorBackendUnavailable,
)
from services.ingester.app.models.anchor import (
    AnchorHead,
    AnchorReceipt,
    AnchorRecord,
    AnchorVerification,
)

logger = logging.getLogger(__name__)


class FabricAnchor:
    """AnchorBackend implementation backed by Hyperledger Fabric via FireFly."""

    def __init__(
        self,
        firefly_url: str,
        namespace: str = "default",
        channel: str = "langledger-channel",
        chaincode: str = "langledger-cc",
        timeout_seconds: int = 30,
        auth_header: str | None = None,
    ):
        self.firefly_url = firefly_url.rstrip("/")
        self.namespace = namespace
        self.channel = channel
        self.chaincode = chaincode
        self.timeout = httpx.Timeout(timeout_seconds, connect=5.0)
        self._headers = {"Content-Type": "application/json"}
        if auth_header:
            self._headers["Authorization"] = auth_header
        # Single shared client — connection pool + keep-alive reuse across
        # invoke/query calls. Must be aclose()'d when the adapter is shut down.
        self._client = httpx.AsyncClient(timeout=self.timeout, headers=self._headers)

    @property
    def name(self) -> str:
        return "fabric"

    async def aclose(self) -> None:
        """Close the underlying HTTP client. Call from app shutdown."""
        await self._client.aclose()

    def _api_base(self) -> str:
        return f"{self.firefly_url}/api/v1/namespaces/{self.namespace}/apis/{self.chaincode}"

    async def _invoke(self, method: str, args: dict[str, Any]) -> dict[str, Any]:
        """POST to /invoke/{method} — write transactions."""
        url = f"{self._api_base()}/invoke/{method}"
        body = {"input": args}
        try:
            resp = await self._client.post(url, json=body)
        except (httpx.ConnectError, httpx.ReadTimeout, httpx.WriteError) as e:
            raise AnchorBackendUnavailable(f"fabric/firefly unreachable: {e}") from e
        return self._handle_response(resp, method)

    async def _query(self, method: str, args: dict[str, Any]) -> dict[str, Any]:
        """POST to /query/{method} — read-only chaincode methods.

        FireFly's contract API requires POST with a JSON body for query
        endpoints (same shape as /invoke); GET is not supported.
        """
        url = f"{self._api_base()}/query/{method}"
        body = {"input": args}
        try:
            resp = await self._client.post(url, json=body)
        except (httpx.ConnectError, httpx.ReadTimeout, httpx.WriteError) as e:
            raise AnchorBackendUnavailable(f"fabric/firefly unreachable: {e}") from e
        return self._handle_response(resp, method)

    def _handle_response(self, resp: httpx.Response, method: str) -> dict[str, Any]:
        if resp.status_code == 404:
            raise AnchorBackendError(f"firefly not found ({method}): {resp.text}")
        if resp.status_code >= 500:
            raise AnchorBackendUnavailable(
                f"firefly 5xx ({method}): {resp.status_code} {resp.text}"
            )
        if resp.status_code >= 400:
            try:
                body = resp.json()
                msg = str(body.get("error", body))
            except Exception:
                msg = resp.text
            if "integrity violation" in msg.lower():
                raise AnchorBackendIntegrityError(msg)
            raise AnchorBackendError(f"firefly 4xx ({method}): {resp.status_code} {msg}")
        try:
            return resp.json()
        except Exception as e:
            raise AnchorBackendError(f"firefly response not JSON ({method}): {e}") from e

    async def write_hash(
        self,
        event_id: str,
        payload_hash: str,
        prev_hash: str,
        tenant_id: str,
    ) -> AnchorReceipt:
        result = await self._invoke(
            "StoreHash",
            {
                "tenantID": tenant_id,
                "eventID": event_id,
                "payloadHash": payload_hash,
                "prevHash": prev_hash,
            },
        )
        output = result.get("output") or result
        if isinstance(output, str):
            output = json.loads(output)

        tx_id = output.get("tx_id") or result.get("id") or ""
        ts_str = output.get("timestamp") or datetime.now(timezone.utc).isoformat()
        consensus_ts = _parse_iso(ts_str)

        return AnchorReceipt(
            backend="fabric",
            transaction_id=tx_id,
            block_number=None,
            sequence_number=output.get("chain_index"),
            consensus_timestamp=consensus_ts,
            gas_cost_wei=None,
        )

    async def get_hash(self, event_id: str, tenant_id: str) -> AnchorRecord | None:
        try:
            result = await self._query(
                "GetHash",
                {"tenantID": tenant_id, "eventID": event_id},
            )
        except AnchorBackendError as e:
            if "not found" in str(e).lower():
                return None
            raise
        output = result.get("output") or result
        if isinstance(output, str):
            output = json.loads(output)
        return AnchorRecord(
            event_id=output["event_id"],
            payload_hash=output["payload_hash"],
            prev_hash=output["prev_hash"],
            tenant_id=output["tenant_id"],
            receipt=AnchorReceipt(
                backend="fabric",
                transaction_id=output.get("tx_id", ""),
                sequence_number=output.get("chain_index"),
                consensus_timestamp=_parse_iso(output["timestamp"]),
            ),
        )

    async def get_head(self, tenant_id: str) -> AnchorHead:
        try:
            result = await self._query("GetChainHead", {"tenantID": tenant_id})
        except AnchorBackendUnavailable:
            # Backend down — caller must NOT treat as genesis or they'll send
            # the wrong prev_hash on the next write and get an integrity violation.
            raise
        except AnchorBackendError:
            # Chaincode reports no head for tenant — return genesis.
            return AnchorHead(
                tenant_id=tenant_id,
                event_id=None,
                payload_hash="0" * 64,
                chain_index=0,
                last_updated=datetime.now(timezone.utc),
            )
        output = result.get("output") or result
        if isinstance(output, str):
            output = json.loads(output)
        ev = output.get("event_id") or None
        return AnchorHead(
            tenant_id=output.get("tenant_id", tenant_id),
            event_id=ev,
            payload_hash=output.get("payload_hash", "0" * 64),
            chain_index=output.get("chain_index", 0),
            last_updated=_parse_iso(
                output.get("updated_at") or datetime.now(timezone.utc).isoformat()
            ),
        )

    async def verify(
        self, event_id: str, expected_hash: str, tenant_id: str
    ) -> AnchorVerification:
        try:
            result = await self._query(
                "VerifyHash",
                {
                    "tenantID": tenant_id,
                    "eventID": event_id,
                    "expectedHash": expected_hash,
                },
            )
        except AnchorBackendUnavailable:
            # CRITICAL: never convert a connectivity failure into match=False.
            # That would let a tampered event pass Layer 3 verification during
            # a transient FireFly outage. Caller must distinguish "unknown" from
            # "verified mismatch".
            raise
        except AnchorBackendError:
            return AnchorVerification(
                found=False,
                stored_hash=None,
                expected_hash=expected_hash,
                match=False,
                backend="fabric",
            )
        output = result.get("output") or result
        if isinstance(output, str):
            output = json.loads(output)
        return AnchorVerification(
            found=output.get("found", False),
            stored_hash=output.get("stored_hash"),
            expected_hash=expected_hash,
            match=output.get("match", False),
            backend="fabric",
        )

    async def healthcheck(self) -> bool:
        url = f"{self.firefly_url}/api/v1/status"
        try:
            resp = await self._client.get(url, timeout=httpx.Timeout(3.0))
            return resp.status_code == 200
        except Exception:
            return False


def _parse_iso(s: str) -> datetime:
    """Parse a chaincode timestamp.

    The protocol guarantees consensus_timestamp is from the chain, NOT local
    wall-clock time. Silently substituting now() on parse failure would lie
    about the integrity guarantee. Fail loud instead.
    """
    if not s:
        raise AnchorBackendError("chaincode returned empty timestamp")
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError as e:
        raise AnchorBackendError(f"chaincode timestamp unparseable: {s!r}") from e
