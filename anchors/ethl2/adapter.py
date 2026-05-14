"""Ethereum L2 anchor backend (Base, Optimism, Arbitrum, or any EVM chain).

Anchors event payload hashes to a deployed LangledgerAnchor contract. Cheap
on L2s — typical write is ~30k gas (~$0.0001 on Base at 2026 prices).

Tradeoffs vs other backends:
- Fully public — anyone can recompute / verify against the public RPC.
- The contract enforces prev_hash chain-link, so on-chain integrity is
  cryptographically guaranteed (like Fabric's chaincode).
- Requires an operator wallet with enough ETH to pay gas.
- Requires deploying the LangledgerAnchor contract once per environment.

Identifiers:
- eventId (UUID string) and tenantId (str) are passed through keccak256 to
  produce bytes32 values on-chain. The mapping is one-way; the contract
  doesn't see plaintext IDs. The ingester maintains the (eventId hex ->
  bytes32) mapping in PG.

Failure classification:
- RPC unreachable / timeout / nonce conflicts: AnchorBackendUnavailable
- AlreadyAnchored revert with matching hash: treated as idempotent success
- AlreadyAnchored revert with different hash: AnchorBackendIntegrityError
- PrevHashMismatch revert: AnchorBackendIntegrityError
- Other contract reverts: AnchorBackendError
"""
from __future__ import annotations
import asyncio
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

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

try:
    from web3 import Web3
    from web3.exceptions import ContractLogicError
    from eth_account import Account
    _WEB3_AVAILABLE = True
except ImportError:
    _WEB3_AVAILABLE = False
    Web3 = None  # type: ignore[assignment,misc]


def _require_web3() -> None:
    if not _WEB3_AVAILABLE:
        raise ImportError(
            "web3 not installed. Install with `pip install langledger[ethl2]` or `pip install web3`."
        )


_ABI_PATH = Path(__file__).parent / "abi.json"


def _keccak(s: str) -> bytes:
    """Keccak-256 of utf-8 bytes; matches Solidity keccak256(abi.encodePacked(...)) for plain strings."""
    from eth_utils import keccak
    return keccak(text=s)


def _bytes32_from_hex(hex_str: str) -> bytes:
    """Convert a 64-char hex string (e.g. our SHA-256 payload hash) to bytes32."""
    if hex_str.startswith("0x"):
        hex_str = hex_str[2:]
    if len(hex_str) != 64:
        raise ValueError(f"expected 64-hex-char string, got {len(hex_str)}")
    return bytes.fromhex(hex_str)


class EthL2Anchor:
    """AnchorBackend implementation backed by an EVM L2 (Base, Optimism, etc.)."""

    def __init__(
        self,
        network: str,
        rpc_url: str,
        private_key: str,
        contract_address: str,
        gas_limit: int = 200_000,
        submit_timeout_seconds: float = 60.0,
    ):
        _require_web3()
        if not rpc_url or not private_key or not contract_address:
            raise ValueError("ethl2 anchor requires rpc_url, private_key, contract_address")

        self.network = network
        self.rpc_url = rpc_url
        self.contract_address = Web3.to_checksum_address(contract_address)
        self.gas_limit = gas_limit
        self.submit_timeout = submit_timeout_seconds

        self._w3 = Web3(Web3.HTTPProvider(rpc_url, request_kwargs={"timeout": 30}))
        self._account = Account.from_key(private_key)
        self._abi = json.loads(_ABI_PATH.read_text())
        self._contract = self._w3.eth.contract(address=self.contract_address, abi=self._abi)

    @property
    def name(self) -> str:
        return "ethl2"

    async def aclose(self) -> None:
        # web3.py HTTPProvider doesn't expose a close; nothing to release.
        pass

    # ---------- writes ----------

    async def write_hash(
        self,
        event_id: str,
        payload_hash: str,
        prev_hash: str,
        tenant_id: str,
    ) -> AnchorReceipt:
        event_id_b32 = _keccak(event_id)
        tenant_id_b32 = _keccak(tenant_id)
        payload_b32 = _bytes32_from_hex(payload_hash)
        prev_b32 = _bytes32_from_hex(prev_hash)

        def _submit() -> dict[str, Any]:
            nonce = self._w3.eth.get_transaction_count(self._account.address)
            gas_price = self._w3.eth.gas_price
            tx = self._contract.functions.storeHash(
                event_id_b32, tenant_id_b32, payload_b32, prev_b32,
            ).build_transaction({
                "from": self._account.address,
                "nonce": nonce,
                "gas": self.gas_limit,
                "gasPrice": gas_price,
                "chainId": self._w3.eth.chain_id,
            })
            signed = self._account.sign_transaction(tx)
            tx_hash = self._w3.eth.send_raw_transaction(signed.raw_transaction)
            receipt = self._w3.eth.wait_for_transaction_receipt(
                tx_hash, timeout=self.submit_timeout,
            )
            return {
                "tx_hash": tx_hash.hex(),
                "block_number": receipt.blockNumber,
                "status": receipt.status,
                "gas_used": receipt.gasUsed,
                "effective_gas_price": getattr(receipt, "effectiveGasPrice", gas_price),
            }

        try:
            result = await asyncio.wait_for(
                asyncio.to_thread(_submit),
                timeout=self.submit_timeout + 5,
            )
        except asyncio.TimeoutError as e:
            raise AnchorBackendUnavailable(f"ethl2 timeout: {e}") from e
        except ContractLogicError as e:
            msg = str(e)
            if "AlreadyAnchored" in msg:
                # Check whether the existing hash matches — if so, idempotent success.
                existing = await self._read_record(event_id_b32)
                if existing and existing["payloadHash"] == payload_b32:
                    return AnchorReceipt(
                        backend="ethl2",
                        transaction_id="",
                        block_number=existing.get("blockNumber"),
                        sequence_number=None,
                        consensus_timestamp=datetime.fromtimestamp(
                            existing.get("timestamp", 0), tz=timezone.utc,
                        ),
                        gas_cost_wei=None,
                    )
                raise AnchorBackendIntegrityError(
                    f"event {event_id} already anchored with different hash"
                ) from e
            if "PrevHashMismatch" in msg:
                raise AnchorBackendIntegrityError(f"prev_hash mismatch: {msg}") from e
            raise AnchorBackendError(f"contract revert: {msg}") from e
        except Exception as e:
            msg = str(e).lower()
            if any(k in msg for k in ("connect", "timeout", "network", "unreachable", "deadline")):
                raise AnchorBackendUnavailable(f"ethl2 rpc unavailable: {e}") from e
            raise AnchorBackendError(f"ethl2 submit error: {e}") from e

        if result["status"] != 1:
            raise AnchorBackendError(f"tx failed (status=0): {result['tx_hash']}")

        gas_wei = result["effective_gas_price"] * result["gas_used"]
        return AnchorReceipt(
            backend="ethl2",
            transaction_id=result["tx_hash"],
            block_number=result["block_number"],
            sequence_number=None,
            consensus_timestamp=datetime.now(timezone.utc),
            gas_cost_wei=int(gas_wei),
        )

    # ---------- reads ----------

    async def _read_record(self, event_id_b32: bytes) -> dict[str, Any] | None:
        def _read() -> dict[str, Any] | None:
            rec = self._contract.functions.getRecord(event_id_b32).call()
            # rec is a tuple: (payloadHash, prevHash, tenantIdHash, blockNumber, timestamp, writer)
            if rec[0] == b"\x00" * 32:
                return None
            return {
                "payloadHash": rec[0],
                "prevHash": rec[1],
                "tenantIdHash": rec[2],
                "blockNumber": rec[3],
                "timestamp": rec[4],
                "writer": rec[5],
            }
        try:
            return await asyncio.to_thread(_read)
        except Exception as e:
            msg = str(e).lower()
            if any(k in msg for k in ("connect", "timeout", "network", "unreachable")):
                raise AnchorBackendUnavailable(f"ethl2 rpc unavailable: {e}") from e
            raise AnchorBackendError(f"ethl2 read error: {e}") from e

    async def get_hash(self, event_id: str, tenant_id: str) -> AnchorRecord | None:
        rec = await self._read_record(_keccak(event_id))
        if rec is None:
            return None
        payload_hex = rec["payloadHash"].hex()
        return AnchorRecord(
            event_id=event_id,
            payload_hash=payload_hex,
            prev_hash=rec["prevHash"].hex(),
            tenant_id=tenant_id,
            receipt=AnchorReceipt(
                backend="ethl2",
                transaction_id="",
                block_number=rec["blockNumber"],
                sequence_number=None,
                consensus_timestamp=datetime.fromtimestamp(rec["timestamp"], tz=timezone.utc),
            ),
        )

    async def get_head(self, tenant_id: str) -> AnchorHead:
        def _read():
            head, count = self._contract.functions.getHead(_keccak(tenant_id)).call()
            return head, count
        try:
            head, count = await asyncio.to_thread(_read)
        except Exception as e:
            msg = str(e).lower()
            if any(k in msg for k in ("connect", "timeout", "network", "unreachable")):
                raise AnchorBackendUnavailable(f"ethl2 rpc unavailable: {e}") from e
            raise AnchorBackendError(f"ethl2 head read error: {e}") from e
        return AnchorHead(
            tenant_id=tenant_id,
            event_id=None,
            payload_hash=head.hex() if head != b"\x00" * 32 else "0" * 64,
            chain_index=int(count),
            last_updated=datetime.now(timezone.utc),
        )

    async def verify(
        self, event_id: str, expected_hash: str, tenant_id: str
    ) -> AnchorVerification:
        def _read():
            found, matches = self._contract.functions.verifyHash(
                _keccak(event_id), _bytes32_from_hex(expected_hash),
            ).call()
            return found, matches
        try:
            found, matches = await asyncio.to_thread(_read)
        except Exception as e:
            msg = str(e).lower()
            if any(k in msg for k in ("connect", "timeout", "network", "unreachable")):
                raise AnchorBackendUnavailable(f"ethl2 rpc unavailable: {e}") from e
            raise AnchorBackendError(f"ethl2 verify error: {e}") from e
        return AnchorVerification(
            found=found,
            stored_hash=expected_hash if matches else (None if not found else "<mismatch>"),
            expected_hash=expected_hash,
            match=matches,
            backend="ethl2",
        )

    async def healthcheck(self) -> bool:
        try:
            block = await asyncio.to_thread(lambda: self._w3.eth.block_number)
            return block > 0
        except Exception:
            return False
