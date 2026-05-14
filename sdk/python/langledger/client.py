"""LangledgerClient — HTTP wrapper for the v2 ingester."""
from __future__ import annotations
import logging
import os
from datetime import datetime, timezone
from enum import Enum
from typing import Any
from uuid import UUID, uuid4

import httpx

from .errors import IngestError, NetworkError, ValidationError

logger = logging.getLogger(__name__)


class FailMode(str, Enum):
    OPEN = "open"      # log + swallow failures (default; never break user code)
    CLOSED = "closed"  # raise on any failure (for compliance buyers)


def _format_timestamp(dt: datetime) -> str:
    """ISO 8601 UTC with microsecond precision and Z suffix. Matches the ingester's canonicalizer."""
    if dt.tzinfo is None:
        raise ValidationError("timestamp must be timezone-aware (UTC)")
    dt_utc = dt.astimezone(timezone.utc)
    return dt_utc.strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"


class LangledgerClient:
    """
    HTTP client for the LangLedger v2 ingester.

    Usage:
        client = LangledgerClient(url="http://localhost:8000", api_key="ll-...")
        receipt = client.ingest(
            trace_id="abc...", span_id="def...", event_type="llm_call",
            input_payload={"prompt": "hi"}, output_payload={"completion": "hello"},
            model_name="gpt-4", tenant_id="my-tenant",
        )
        # receipt: {"event_id": "...", "payload_hash": "...", "chain_hash": "...", ...}

    The SDK is thread-safe and reentrant: httpx clients pool connections.
    """

    def __init__(
        self,
        url: str | None = None,
        api_key: str | None = None,
        timeout_seconds: float = 10.0,
        fail_mode: FailMode = FailMode.OPEN,
        default_tenant_id: str = "default",
        # Test/injection hooks
        _client: httpx.Client | None = None,
        _async_client: httpx.AsyncClient | None = None,
    ):
        self.url = (url or os.getenv("LANGLEDGER_SDK_URL") or "http://localhost:8000").rstrip("/")
        self.api_key = api_key or os.getenv("LANGLEDGER_SDK_API_KEY") or ""
        self.fail_mode = fail_mode
        self.default_tenant_id = default_tenant_id
        self._timeout = httpx.Timeout(timeout_seconds, connect=min(5.0, timeout_seconds))
        headers = {"content-type": "application/json"}
        if self.api_key:
            headers["x-langledger-api-key"] = self.api_key
        self._headers = headers
        self._client = _client or httpx.Client(timeout=self._timeout, headers=headers)
        self._async_client = _async_client or httpx.AsyncClient(timeout=self._timeout, headers=headers)

    def close(self) -> None:
        self._client.close()

    async def aclose(self) -> None:
        await self._async_client.aclose()

    def __enter__(self) -> "LangledgerClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    async def __aenter__(self) -> "LangledgerClient":
        return self

    async def __aexit__(self, *exc) -> None:
        await self.aclose()

    def _build_payload(
        self,
        *,
        trace_id: str,
        span_id: str,
        event_type: str,
        input_payload: dict,
        output_payload: dict,
        parent_span_id: str | None = None,
        timestamp: datetime | None = None,
        model_name: str | None = None,
        tenant_id: str | None = None,
        metadata: dict | None = None,
        cost_usd: float | None = None,
        latency_ms: int | None = None,
        event_id: UUID | str | None = None,
    ) -> dict[str, Any]:
        ts = timestamp or datetime.now(timezone.utc)
        body: dict[str, Any] = {
            "event_id": str(event_id) if event_id is not None else str(uuid4()),
            "trace_id": trace_id,
            "span_id": span_id,
            "parent_span_id": parent_span_id,
            "event_type": event_type,
            "timestamp": _format_timestamp(ts),
            "model_name": model_name,
            "tenant_id": tenant_id or self.default_tenant_id,
            "input_payload": input_payload,
            "output_payload": output_payload,
            "metadata": metadata or {},
        }
        if cost_usd is not None:
            body["cost_usd"] = cost_usd
        if latency_ms is not None:
            body["latency_ms"] = latency_ms
        return body

    def _handle_response(self, response: httpx.Response) -> dict[str, Any]:
        if 200 <= response.status_code < 300:
            return response.json()
        raise IngestError(response.status_code, response.text)

    def _handle_failure(self, exc: Exception) -> None:
        """Apply fail_mode policy."""
        if self.fail_mode is FailMode.CLOSED:
            raise exc
        logger.warning("langledger ingest failed (fail_open): %s", exc)

    # ---------- Sync ----------

    def ingest(
        self,
        *,
        trace_id: str,
        span_id: str,
        event_type: str,
        input_payload: dict,
        output_payload: dict,
        parent_span_id: str | None = None,
        timestamp: datetime | None = None,
        model_name: str | None = None,
        tenant_id: str | None = None,
        metadata: dict | None = None,
        cost_usd: float | None = None,
        latency_ms: int | None = None,
        event_id: UUID | str | None = None,
    ) -> dict[str, Any] | None:
        body = self._build_payload(
            trace_id=trace_id, span_id=span_id, event_type=event_type,
            input_payload=input_payload, output_payload=output_payload,
            parent_span_id=parent_span_id, timestamp=timestamp,
            model_name=model_name, tenant_id=tenant_id, metadata=metadata,
            cost_usd=cost_usd, latency_ms=latency_ms, event_id=event_id,
        )
        try:
            resp = self._client.post(f"{self.url}/v1/events", json=body)
            return self._handle_response(resp)
        except (httpx.ConnectError, httpx.ReadTimeout, httpx.WriteError, httpx.ConnectTimeout) as e:
            self._handle_failure(NetworkError(str(e)))
            return None
        except IngestError as e:
            self._handle_failure(e)
            return None

    def ingest_batch(self, events: list[dict]) -> dict[str, Any] | None:
        """Forward a pre-built list of event dicts to /v1/events/batch."""
        try:
            resp = self._client.post(f"{self.url}/v1/events/batch", json=events)
            return self._handle_response(resp)
        except (httpx.ConnectError, httpx.ReadTimeout, httpx.WriteError, httpx.ConnectTimeout) as e:
            self._handle_failure(NetworkError(str(e)))
            return None
        except IngestError as e:
            self._handle_failure(e)
            return None

    def health(self) -> dict[str, Any]:
        return self._client.get(f"{self.url}/health").json()

    # ---------- Public read API ----------
    #
    # Read helpers wrap transport faults as NetworkError so callers always see
    # the same exception contract as the write path. Read failures are not
    # silently swallowed (no fail_mode policy applies here) — a caller doing
    # client.get_event(id) NEEDS to know if the read failed; returning None
    # would hide it. So we always raise.

    _TRANSPORT_EXC = (httpx.ConnectError, httpx.ReadTimeout, httpx.WriteError, httpx.ConnectTimeout)

    def get_event(self, event_id: str | UUID) -> dict[str, Any]:
        """GET /v1/events/{event_id}. Raises IngestError on non-2xx, NetworkError on transport fault."""
        try:
            resp = self._client.get(f"{self.url}/v1/events/{event_id}")
        except self._TRANSPORT_EXC as e:
            raise NetworkError(str(e)) from e
        return self._handle_response(resp)

    def list_events(
        self,
        *,
        tenant_id: str | None = None,
        trace_id: str | None = None,
        event_type: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        """GET /v1/events with optional filters. Returns {events, total, limit, offset}."""
        params: dict[str, Any] = {"limit": limit, "offset": offset}
        if tenant_id is not None:
            params["tenant_id"] = tenant_id
        if trace_id is not None:
            params["trace_id"] = trace_id
        if event_type is not None:
            params["event_type"] = event_type
        try:
            resp = self._client.get(f"{self.url}/v1/events", params=params)
        except self._TRANSPORT_EXC as e:
            raise NetworkError(str(e)) from e
        return self._handle_response(resp)

    def verify_event(self, event_id: str | UUID) -> dict[str, Any]:
        """GET /v1/verify/{event_id}. Returns the full 4-layer verification result."""
        try:
            resp = self._client.get(f"{self.url}/v1/verify/{event_id}")
        except self._TRANSPORT_EXC as e:
            raise NetworkError(str(e)) from e
        return self._handle_response(resp)

    def verify_chain(self, tenant_id: str | None = None) -> dict[str, Any]:
        """GET /v1/verify/chain. Defaults to self.default_tenant_id if not specified."""
        tid = tenant_id or self.default_tenant_id
        try:
            resp = self._client.get(f"{self.url}/v1/verify/chain", params={"tenant_id": tid})
        except self._TRANSPORT_EXC as e:
            raise NetworkError(str(e)) from e
        return self._handle_response(resp)

    # ---------- Public read API (async) ----------

    async def aget_event(self, event_id: str | UUID) -> dict[str, Any]:
        try:
            resp = await self._async_client.get(f"{self.url}/v1/events/{event_id}")
        except self._TRANSPORT_EXC as e:
            raise NetworkError(str(e)) from e
        return self._handle_response(resp)

    async def averify_event(self, event_id: str | UUID) -> dict[str, Any]:
        try:
            resp = await self._async_client.get(f"{self.url}/v1/verify/{event_id}")
        except self._TRANSPORT_EXC as e:
            raise NetworkError(str(e)) from e
        return self._handle_response(resp)

    # ---------- Async ----------

    async def aingest(
        self,
        *,
        trace_id: str,
        span_id: str,
        event_type: str,
        input_payload: dict,
        output_payload: dict,
        parent_span_id: str | None = None,
        timestamp: datetime | None = None,
        model_name: str | None = None,
        tenant_id: str | None = None,
        metadata: dict | None = None,
        cost_usd: float | None = None,
        latency_ms: int | None = None,
        event_id: UUID | str | None = None,
    ) -> dict[str, Any] | None:
        body = self._build_payload(
            trace_id=trace_id, span_id=span_id, event_type=event_type,
            input_payload=input_payload, output_payload=output_payload,
            parent_span_id=parent_span_id, timestamp=timestamp,
            model_name=model_name, tenant_id=tenant_id, metadata=metadata,
            cost_usd=cost_usd, latency_ms=latency_ms, event_id=event_id,
        )
        try:
            resp = await self._async_client.post(f"{self.url}/v1/events", json=body)
            return self._handle_response(resp)
        except (httpx.ConnectError, httpx.ReadTimeout, httpx.WriteError, httpx.ConnectTimeout) as e:
            self._handle_failure(NetworkError(str(e)))
            return None
        except IngestError as e:
            self._handle_failure(e)
            return None
