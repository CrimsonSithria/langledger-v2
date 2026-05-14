"""End-to-end: SDK → real running ingester → verify endpoint.

Skipped automatically unless LANGLEDGER_E2E_URL is set (because it needs
a live ingester + Postgres). Run with:

    docker run -d --name ll-test-pg -e POSTGRES_USER=langledger \\
      -e POSTGRES_PASSWORD=langledger -e POSTGRES_DB=langledger_test \\
      -p 5436:5432 postgres:16-alpine
    sleep 3
    DATABASE_URL=postgresql+asyncpg://langledger:langledger@localhost:5436/langledger_test \\
    ANCHOR_BACKEND=none INGESTER_PORT=8765 \\
    .venv/bin/python -m uvicorn services.ingester.app.main:app --port 8765 &
    LANGLEDGER_E2E_URL=http://127.0.0.1:8765 \\
    .venv/bin/python -m pytest sdk/python/tests/e2e -v

Proves the full loop:
    1. SDK builds a CanonicalEvent and POSTs it
    2. Server hashes it (matching the SDK's client-side compute_payload_hash)
    3. Server returns receipt with payload_hash/chain_hash
    4. SDK's verify endpoint recomputes and returns is_valid=True
"""
from __future__ import annotations
import os
import uuid

import pytest

E2E_URL = os.getenv("LANGLEDGER_E2E_URL")

pytestmark = pytest.mark.skipif(
    E2E_URL is None,
    reason="LANGLEDGER_E2E_URL not set; skipping live SDK end-to-end test",
)


def test_sdk_ingest_then_verify_full_loop():
    """SDK ingests an event, then queries /v1/verify/{id}, is_valid=True."""
    from langledger import LangledgerClient

    tenant = f"sdk-e2e-{uuid.uuid4().hex[:8]}"
    trace = f"trace-{uuid.uuid4().hex[:12]}"
    span = f"span-{uuid.uuid4().hex[:8]}"

    with LangledgerClient(url=E2E_URL) as client:
        receipt = client.ingest(
            trace_id=trace,
            span_id=span,
            event_type="llm_call",
            tenant_id=tenant,
            input_payload={"prompt": "What is 2+2?"},
            output_payload={"completion": "4"},
            model_name="test-model",
            metadata={"sdk_e2e": True},
        )
        assert receipt is not None
        assert receipt["payload_hash"]
        assert receipt["chain_hash"]
        assert receipt["chain_index"] == 0

        verify = client.verify_event(receipt["event_id"])
        assert verify["is_valid"] is True
        assert verify["layer_1_content"]["valid"] is True
        assert verify["layer_2_chain"]["valid"] is True
        assert verify["dev_mode"] is True


def test_sdk_canonicalizer_matches_server_payload_hash():
    """The SDK's compute_payload_hash and the server's MUST agree.

    Recompute the hash locally from the same fields used by the public
    ingest() helper. The server's stored payload_hash must equal our local
    hash. This is the byte-for-byte canonicalization contract.
    """
    from langledger import LangledgerClient
    from langledger.canonicalize import compute_payload_hash

    tenant = f"sdk-e2e-{uuid.uuid4().hex[:8]}"
    trace = f"trace-{uuid.uuid4().hex[:12]}"
    span = f"span-{uuid.uuid4().hex[:8]}"

    with LangledgerClient(url=E2E_URL) as client:
        receipt = client.ingest(
            trace_id=trace,
            span_id=span,
            event_type="llm_call",
            tenant_id=tenant,
            input_payload={"q": "hi"},
            output_payload={"a": "hello"},
            model_name="gpt-4",
        )
        assert receipt is not None
        server_hash = receipt["payload_hash"]

        # Pull the full event record and recompute locally over the exact
        # fields the server hashed.
        ev = client.get_event(receipt["event_id"])
        local_hash = compute_payload_hash(ev)
        assert local_hash == server_hash, (
            f"SDK/server canonicalizer drift: local={local_hash} server={server_hash}"
        )


def test_sdk_decorator_full_loop():
    """@observe decorator wraps a fn → SDK ingests automatically → verify."""
    from langledger import LangledgerClient, observe

    tenant = f"sdk-deco-{uuid.uuid4().hex[:8]}"

    with LangledgerClient(url=E2E_URL, default_tenant_id=tenant) as client:

        @observe(client=client, event_type="llm_call", model_name="test-model")
        def my_llm_call(prompt: str) -> str:
            return f"echo: {prompt}"

        result = my_llm_call("hello sdk")
        assert result == "echo: hello sdk"

        events = client.list_events(tenant_id=tenant, limit=5)
        assert events["total"] >= 1
        ev = events["events"][0]
        assert ev["event_type"] == "llm_call"
        assert ev["model_name"] == "test-model"
        assert ev["input_payload"]["args"][0] == "hello sdk"
        assert ev["output_payload"]["result"] == "echo: hello sdk"

        v = client.verify_event(ev["event_id"])
        assert v["is_valid"] is True
