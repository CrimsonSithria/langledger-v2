# langledger

[![Status: Alpha](https://img.shields.io/badge/status-alpha-orange.svg)](https://github.com/CrimsonSithria/langledger-v2)
[![Python](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](./LICENSE)

**Tamper-evident audit logs for LLM applications.** Drop into your agent, decorator,
or LLM client; every call is hashed into a per-tenant chain that auditors can
verify offline.

This is the Python SDK for the [LangLedger v2](https://github.com/CrimsonSithria/langledger-v2)
ingester. It ships a thin HTTP client, a `@observe` decorator, trace-propagation
helpers, and offline hash verification.

---

## Quick start

```bash
pip install langledger
```

```python
from langledger import LangledgerClient, observe

client = LangledgerClient(
    url="https://ledger.example.com",
    api_key="ll-...",
    default_tenant_id="acme",
)

@observe(client, event_type="llm_call", model_name="gpt-4o")
def summarize(text: str) -> str:
    # your LLM call here
    return "summary..."

summarize("Hello, world.")
# → POST /v1/events with input/output/latency/trace_id captured.
```

That's it. Each call writes one chained, signed event to the ledger.

---

## Status

**Alpha (`2.0.0a0`)** — API surface is stabilizing; expect minor breakages
before `2.0.0`. The wire protocol and canonical hashing are locked: a
known-vector test in this package matches the server-side canonicalizer
byte-for-byte.

---

## Features

- **Synchronous + async HTTP client.** Built on `httpx`, connection-pooled,
  context-manager aware.
- **`@observe` decorator.** One-line instrumentation for any sync or async
  function. Captures args, return value, latency, exceptions.
- **Trace propagation.** OpenTelemetry-compatible `trace_id` (16 bytes) and
  `span_id` (8 bytes) via `contextvars`, so nested calls share a trace.
- **Fail-open by default.** Network or 5xx failures are logged and swallowed.
  Switch to `FailMode.CLOSED` if you need hard guarantees for compliance.
- **Offline hash verification.** `compute_payload_hash(event)` reproduces
  the server's SHA-256 payload hash, so you can verify receipts on the
  client without trusting the network.
- **Integration adapters** (optional extras):
  - `langledger.integrations.openai.wrap` — wrap an `openai.OpenAI()` client.
  - `langledger.integrations.langchain.LangledgerCallback` — drop into any
    LangChain / LangGraph runnable.
  - `langledger.integrations.claude_agent.LangledgerHook` — hook for the
    [Claude Agent SDK](https://docs.anthropic.com/en/api/agent-sdk).

---

## Configuration

### Constructor kwargs

```python
LangledgerClient(
    url: str | None = None,            # default: env LANGLEDGER_SDK_URL or http://localhost:8000
    api_key: str | None = None,        # default: env LANGLEDGER_SDK_API_KEY
    timeout_seconds: float = 10.0,
    fail_mode: FailMode = FailMode.OPEN,
    default_tenant_id: str = "default",
)
```

### Environment variables

| Variable                    | Purpose                              |
|-----------------------------|--------------------------------------|
| `LANGLEDGER_SDK_URL`        | Base URL of the ingester             |
| `LANGLEDGER_SDK_API_KEY`    | API key sent as `x-langledger-api-key` |

### Fail modes

| Mode                | Behavior                                                                 |
|---------------------|--------------------------------------------------------------------------|
| `FailMode.OPEN`     | (default) Network errors and 5xx responses are logged and swallowed. Your app never crashes because the ledger is down. |
| `FailMode.CLOSED`   | Any failure raises `NetworkError` or `IngestError`. Use this when you need a hard audit guarantee (e.g. SOC 2 in-scope flows). |

---

## Async

Every method has an async sibling.

```python
import asyncio
from langledger import LangledgerClient

async def main():
    async with LangledgerClient(url="https://...") as client:
        await client.aingest(
            trace_id="...",
            span_id="...",
            event_type="llm_call",
            input_payload={"prompt": "hi"},
            output_payload={"completion": "hello"},
        )

asyncio.run(main())
```

The `@observe` decorator detects coroutine functions automatically — no
separate decorator required.

---

## Trace propagation

```python
from langledger import new_span, current_trace_id

with new_span() as (trace_id, span_id):
    # all @observe-decorated calls inside this block share trace_id
    do_work()
    print(current_trace_id())  # same trace_id
```

`new_span(trace_id=..., parent_span_id=...)` lets you join an existing
distributed trace.

---

## Offline hash verification

The ingester returns `{event_id, payload_hash, chain_hash, ...}` for every
event. To verify a payload hash without trusting the network:

```python
from langledger.canonicalize import compute_payload_hash

local_hash = compute_payload_hash({
    "event_id": "11111111-1111-1111-1111-111111111111",
    "trace_id": "trace-a",
    "span_id": "span-a",
    "parent_span_id": None,
    "event_type": "llm_call",
    "timestamp": "2026-05-15T12:00:00.000000Z",
    "model_name": "test-model",
    "tenant_id": "default",
    "input_payload": {"q": "hi"},
    "output_payload": {"a": "hello"},
    "metadata": {},
})
assert local_hash == server_returned_hash
```

The canonicalizer here mirrors `services/ingester/app/services/hashchain.py`
exactly; a pinned test vector in this package fails the build if they drift.

---

## Integrations

The core SDK is dependency-light (`httpx` only). Adapters live behind extras.

### Vanilla decorator (no extras)

```python
from langledger import LangledgerClient, observe

client = LangledgerClient()

@observe(client, event_type="agent_decision")
def decide(state): ...
```

### OpenAI

```bash
pip install "langledger[openai]"
```

```python
from openai import OpenAI
from langledger import LangledgerClient
from langledger.integrations.openai import wrap

client = LangledgerClient()
oai = wrap(OpenAI(), client)
oai.chat.completions.create(model="gpt-4o", messages=[...])
# → each completion writes one event with prompt + response + usage.
```

### LangChain / LangGraph

```bash
pip install "langledger[langchain]"
```

```python
from langchain_openai import ChatOpenAI
from langledger import LangledgerClient
from langledger.integrations.langchain import LangledgerCallback

ll = LangledgerClient()
llm = ChatOpenAI(model="gpt-4o", callbacks=[LangledgerCallback(ll)])
llm.invoke("Hello")
```

Works the same way in LangGraph — pass the callback when compiling the graph.

### Claude Agent SDK

```bash
pip install "langledger[anthropic]"
```

```python
from claude_agent_sdk import ClaudeSDKClient, ClaudeAgentOptions
from langledger import LangledgerClient
from langledger.integrations.claude_agent import LangledgerHook

ll = LangledgerClient()
options = ClaudeAgentOptions(hooks={"PostToolUse": [LangledgerHook(ll)]})

async with ClaudeSDKClient(options=options) as agent:
    await agent.query("...")
```

Each `PostToolUse` event is recorded with the tool name, inputs, and result.

---

## Development

```bash
pip install -e ".[dev]"
pytest tests/ -v
```

The test suite covers:

- HTTP behavior (happy path, 5xx, network errors, batch, health) under both fail modes.
- Decorator behavior (sync, async, args/result capture, exception capture, trace inheritance).
- Canonical-JSON hashing (sort, whitespace, Decimal, UUID, timestamps, error cases).
- A pinned known-vector hash test that locks the SDK to the server canonicalizer.

---

## Links

- Main project: [`langledger-v2`](https://github.com/CrimsonSithria/langledger-v2)
- Architecture: [`docs/ARCHITECTURE.md`](https://github.com/CrimsonSithria/langledger-v2/blob/main/docs/ARCHITECTURE.md)
- Issues: [GitHub Issues](https://github.com/CrimsonSithria/langledger-v2/issues)

---

## License

MIT
