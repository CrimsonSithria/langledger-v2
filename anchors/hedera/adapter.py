"""Hedera Consensus Service (HCS) anchor backend.

Anchors event payload hashes by submitting JSON messages to an HCS topic.
HCS provides aBFT consensus timestamps and a public, immutable sequence
that anyone can audit via Hedera's mirror nodes -- no LangLedger account
required.

Message shape submitted to HCS:
    {
      "event_id": "<uuid>",
      "tenant_id": "<str>",
      "payload_hash": "<64-hex>",
      "prev_hash":    "<64-hex>",
      "ts":           "<iso-8601-utc>"
    }

Verification path: query the mirror node, parse the stored message, and
compare its payload_hash to expected_hash.

Cost: ~$0.0001 USD per submission as of May 2026 -- economical even at
high event rates. For ultra-high volume, use the Merkle batcher instead
of per-event anchoring.

Package note: the original `hedera-sdk-python` was renamed to
`hiero-sdk-python` after Hedera donated the project to the Linux
Foundation (Hiero). This adapter imports `hiero_sdk_python` and falls
back to `hedera_sdk_python` for older installs.

Limitations:
- Fabric-style "previous hash MUST equal head" integrity check is NOT
  enforced on Hedera; HCS is append-only by design but doesn't run
  application logic. To detect tampering, the verify step recomputes
  the chain locally from PG and confirms each chain_index matches the
  hash at the corresponding HCS sequence number.
- get_head returns the highest sequence_number for this topic (not
  per-tenant) since HCS topics are flat sequences. Per-tenant
  separation can be achieved by using separate topics per tenant
  (Phase 7 multi-tenancy).
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
from datetime import UTC, datetime
from typing import Any

import httpx

from anchors.common.interface import (
    AnchorBackendError,
    AnchorBackendUnavailable,
)
from services.ingester.app.models.anchor import (
    AnchorHead,
    AnchorReceipt,
    AnchorRecord,
    AnchorVerification,
)

logger = logging.getLogger(__name__)


# Prefer hiero-sdk-python (current maintained name), fall back to the legacy
# hedera-sdk-python for older environments. Both expose the same surface for
# the symbols we need.
try:  # pragma: no cover - import-time discovery
    from hiero_sdk_python import (  # type: ignore[import-not-found]
        AccountId,
        Client,
        Network,
        PrivateKey,
        TopicId,
        TopicMessageSubmitTransaction,
    )
    _HEDERA_AVAILABLE = True
except ImportError:  # pragma: no cover
    try:
        from hedera_sdk_python import (  # type: ignore[import-not-found,no-redef]
            AccountId,
            Client,
            Network,
            PrivateKey,
            TopicId,
            TopicMessageSubmitTransaction,
        )
        _HEDERA_AVAILABLE = True
    except ImportError:
        _HEDERA_AVAILABLE = False
        Client = None  # type: ignore[assignment,misc]
        AccountId = None  # type: ignore[assignment,misc]
        PrivateKey = None  # type: ignore[assignment,misc]
        TopicId = None  # type: ignore[assignment,misc]
        TopicMessageSubmitTransaction = None  # type: ignore[assignment,misc]
        Network = None  # type: ignore[assignment,misc]


def _require_hedera() -> None:
    if not _HEDERA_AVAILABLE:
        raise ImportError(
            "Hedera SDK not installed. Install with "
            "`pip install hiero-sdk-python` (or the legacy `hedera-sdk-python`)."
        )


class HederaAnchor:
    """AnchorBackend implementation backed by Hedera Consensus Service."""

    def __init__(
        self,
        network: str,           # "testnet" | "mainnet" | "previewnet"
        operator_id: str,       # "0.0.xxxxxx"
        operator_key: str,      # DER-encoded ED25519 private key
        topic_id: str,          # "0.0.yyyyyy"
        mirror_node_url: str = "https://testnet.mirrornode.hedera.com",
        submit_timeout_seconds: float = 30.0,
    ):
        _require_hedera()
        self.network = network
        self.operator_id = operator_id
        self.operator_key_str = operator_key
        self.topic_id_str = topic_id
        self.mirror_node_url = mirror_node_url.rstrip("/")
        self.submit_timeout = submit_timeout_seconds

        # Build the SDK client. The SDK calls are synchronous gRPC; we wrap
        # them with asyncio.to_thread so the FastAPI event loop isn't blocked
        # during submissions.
        self._client = self._build_client(network)
        self._operator_account = AccountId.from_string(operator_id)
        self._operator_key = PrivateKey.from_string(operator_key)
        self._client.set_operator(self._operator_account, self._operator_key)
        self._topic_id = TopicId.from_string(topic_id)

        # Shared HTTP client for mirror-node queries (verify path)
        self._http = httpx.AsyncClient(
            base_url=self.mirror_node_url,
            timeout=httpx.Timeout(10.0, connect=5.0),
        )

    @staticmethod
    def _build_client(network: str) -> Any:
        """Construct the Hedera Client for the given network."""
        net = (network or "testnet").lower()
        if net == "mainnet" and hasattr(Client, "for_mainnet"):
            return Client.for_mainnet()
        if net == "previewnet" and hasattr(Client, "for_previewnet"):
            return Client.for_previewnet()
        if hasattr(Client, "for_testnet"):
            return Client.for_testnet()
        # Final fallback: instantiate with a Network if the for_* helpers are missing.
        return Client(Network()) if Network is not None else Client()

    @property
    def name(self) -> str:
        return "hedera"

    async def aclose(self) -> None:
        await self._http.aclose()
        if hasattr(self._client, "close"):
            try:
                await asyncio.to_thread(self._client.close)
            except Exception:  # noqa: BLE001 - best-effort shutdown
                pass

    # ---------- write ----------

    async def write_hash(
        self,
        event_id: str,
        payload_hash: str,
        prev_hash: str,
        tenant_id: str,
    ) -> AnchorReceipt:
        message_obj = {
            "event_id": event_id,
            "tenant_id": tenant_id,
            "payload_hash": payload_hash,
            "prev_hash": prev_hash,
            "ts": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        }
        message = json.dumps(message_obj, sort_keys=True, separators=(",", ":")).encode("utf-8")

        def _submit() -> tuple[Any, Any]:
            tx = (
                TopicMessageSubmitTransaction()
                .set_topic_id(self._topic_id)
                .set_message(message)
            )
            resp = tx.execute(self._client)
            receipt = resp.get_receipt(self._client)
            # receipt has topic_sequence_number; consensus_timestamp lives on
            # the TransactionRecord (separate query). Skip the record query
            # by default to avoid an extra round-trip -- local wall-clock is
            # used as a fallback for consensus_timestamp.
            return resp, receipt

        try:
            resp, receipt = await asyncio.wait_for(
                asyncio.to_thread(_submit),
                timeout=self.submit_timeout,
            )
        except TimeoutError as e:
            raise AnchorBackendUnavailable(f"hedera submit timeout: {e}") from e
        except Exception as e:  # noqa: BLE001 - SDK exception surface is wide
            msg = str(e).lower()
            if any(k in msg for k in ("network", "timeout", "connect", "unavailable", "deadline")):
                raise AnchorBackendUnavailable(f"hedera submit failed: {e}") from e
            raise AnchorBackendError(f"hedera submit error: {e}") from e

        seq = getattr(receipt, "topic_sequence_number", None) or getattr(
            receipt, "topicSequenceNumber", None
        )
        tx_id = str(
            getattr(resp, "transaction_id", None) or getattr(resp, "transactionId", "")
        )
        consensus_ts = self._extract_consensus_ts(receipt) or datetime.now(UTC)

        return AnchorReceipt(
            backend="hedera",
            transaction_id=tx_id,
            block_number=None,
            sequence_number=int(seq) if seq is not None else None,
            consensus_timestamp=consensus_ts,
            gas_cost_wei=None,
        )

    @staticmethod
    def _extract_consensus_ts(receipt: Any) -> datetime | None:
        ct = getattr(receipt, "consensus_timestamp", None) or getattr(
            receipt, "consensusTimestamp", None
        )
        if ct is None:
            return None
        if isinstance(ct, datetime):
            return ct if ct.tzinfo else ct.replace(tzinfo=UTC)
        seconds = getattr(ct, "seconds", None)
        nanos = getattr(ct, "nanos", 0)
        if seconds is not None:
            return datetime.fromtimestamp(int(seconds) + int(nanos) / 1e9, tz=UTC)
        return None

    # ---------- read / verify via mirror node ----------

    async def get_hash(
        self,
        event_id: str,
        tenant_id: str,
    ) -> AnchorRecord | None:
        """Linear scan the topic via mirror node, return the matching message.

        For high-volume topics this is too slow; a production deployment should
        cache (event_id -> sequence_number) in PG (anchor_records.sequence_number
        is already populated by write_hash). The ingester's Layer 3 verify
        endpoint can look up the sequence_number from PG and call _get_message
        directly. This linear fallback is kept for the rare case where PG is
        unavailable / out of sync.
        """
        try:
            messages = await self._fetch_messages(limit=100)
        except (httpx.ConnectError, httpx.ReadTimeout) as e:
            raise AnchorBackendUnavailable(f"hedera mirror node unreachable: {e}") from e

        for msg in messages:
            try:
                body = json.loads(msg.get("message", ""))
            except Exception:  # noqa: BLE001 - skip malformed messages
                continue
            if body.get("event_id") == event_id and body.get("tenant_id") == tenant_id:
                return AnchorRecord(
                    event_id=event_id,
                    payload_hash=body["payload_hash"],
                    prev_hash=body["prev_hash"],
                    tenant_id=tenant_id,
                    receipt=AnchorReceipt(
                        backend="hedera",
                        transaction_id="",
                        sequence_number=msg.get("sequence_number"),
                        consensus_timestamp=self._parse_mirror_ts(msg.get("consensus_timestamp"))
                        or datetime.now(UTC),
                    ),
                )
        return None

    async def get_head(self, tenant_id: str) -> AnchorHead:
        """Return the highest-sequence message currently in the topic.

        Note: HCS topics are flat; the head isn't per-tenant in this adapter.
        Multi-topic-per-tenant is a Phase 7 follow-up.
        """
        try:
            messages = await self._fetch_messages(limit=1, order="desc")
        except (httpx.ConnectError, httpx.ReadTimeout) as e:
            raise AnchorBackendUnavailable(f"hedera mirror node unreachable: {e}") from e
        if not messages:
            return AnchorHead(
                tenant_id=tenant_id,
                event_id=None,
                payload_hash="0" * 64,
                chain_index=0,
                last_updated=datetime.now(UTC),
            )
        top = messages[0]
        try:
            body = json.loads(top.get("message", "{}") or "{}")
        except Exception:  # noqa: BLE001 - malformed head message; degrade gracefully
            body = {}
        return AnchorHead(
            tenant_id=tenant_id,
            event_id=body.get("event_id"),
            payload_hash=body.get("payload_hash", "0" * 64),
            chain_index=int(top.get("sequence_number") or 0),
            last_updated=self._parse_mirror_ts(top.get("consensus_timestamp"))
            or datetime.now(UTC),
        )

    async def verify(
        self,
        event_id: str,
        expected_hash: str,
        tenant_id: str,
    ) -> AnchorVerification:
        """Look up the message on the mirror node and compare payload_hash."""
        record = await self.get_hash(event_id, tenant_id)
        if record is None:
            return AnchorVerification(
                found=False,
                stored_hash=None,
                expected_hash=expected_hash,
                match=False,
                backend="hedera",
            )
        return AnchorVerification(
            found=True,
            stored_hash=record.payload_hash,
            expected_hash=expected_hash,
            match=record.payload_hash == expected_hash,
            backend="hedera",
        )

    async def healthcheck(self) -> bool:
        try:
            resp = await self._http.get(
                "/api/v1/network/nodes",
                params={"limit": 1},
                timeout=httpx.Timeout(3.0),
            )
            return resp.status_code == 200
        except Exception:  # noqa: BLE001 - any failure = unhealthy
            return False

    # ---------- mirror-node helpers ----------

    async def _fetch_messages(
        self,
        *,
        limit: int = 100,
        order: str = "asc",
    ) -> list[dict[str, Any]]:
        params = {"limit": limit, "order": order}
        resp = await self._http.get(
            f"/api/v1/topics/{self.topic_id_str}/messages",
            params=params,
        )
        if resp.status_code >= 500:
            raise AnchorBackendUnavailable(f"mirror node 5xx: {resp.status_code}")
        if resp.status_code >= 400:
            raise AnchorBackendError(
                f"mirror node 4xx: {resp.status_code} {resp.text[:200]}"
            )
        body = resp.json()
        # Mirror node returns
        #   {"messages": [{message: base64, sequence_number, consensus_timestamp, ...}], ...}
        out: list[dict[str, Any]] = []
        for m in body.get("messages", []):
            decoded = m.get("message", "")
            try:
                decoded = base64.b64decode(decoded).decode("utf-8")
            except Exception:  # noqa: BLE001 - already decoded / malformed; keep raw
                pass
            out.append({**m, "message": decoded})
        return out

    @staticmethod
    def _parse_mirror_ts(s: str | None) -> datetime | None:
        """Mirror node returns timestamps like '1700000000.123456789'."""
        if not s:
            return None
        try:
            secs, _, nanos = str(s).partition(".")
            return datetime.fromtimestamp(
                int(secs) + (int(nanos) if nanos else 0) / 1e9,
                tz=UTC,
            )
        except Exception:  # noqa: BLE001 - unknown ts format
            return None
