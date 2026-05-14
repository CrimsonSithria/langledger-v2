# LangLedger v2

**Tamper-evident audit logs for LLM applications.** Pluggable anchor backends, Python SDK with four framework integrations, public no-login verification.

![Status](https://img.shields.io/badge/status-Phase%207-green)
![Tests](https://img.shields.io/badge/tests-158%20passing-brightgreen)
![License](https://img.shields.io/badge/license-MIT-green)
![Python](https://img.shields.io/badge/python-3.12-blue)
![CI](https://img.shields.io/badge/CI-GitHub%20Actions-blue)

> LangLedger v2 is **runnable end-to-end today**: ingester, hash chain, Fabric / Hedera / Ethereum-L2 anchors, Python SDK with four LLM-framework integrations, public auditor portal, API-key auth, rate limiting, anchor reconciler, Helm chart. Phase 6 (periodic Merkle-root anchoring) is the only remaining roadmap item.

---

## Why LangLedger v2

LLM applications are entering regulated industries — finance, healthcare, legal, public sector — where "what did the model actually say, and can you prove it wasn't tampered with?" is no longer optional. The **EU AI Act Article 12** logging obligations for high-risk AI systems become enforceable on **August 2, 2026**, requiring providers to maintain automatically generated logs with sufficient integrity for post-hoc audit.

Existing LLM-observability platforms (Langfuse, LangSmith, Phoenix) are excellent at debugging and analytics, but their logs live in a mutable database controlled by the operator — which is exactly what regulators and third-party auditors no longer accept on faith.

**LangLedger v2 sits next to your existing observability stack and gives each event a cryptographic receipt anchored to an immutable ledger of your choice** — permissioned (Hyperledger Fabric), public low-cost (Hedera Consensus Service), or public smart-contract (Ethereum L2 — Base / Optimism). Auditors verify any event via a public portal without touching your infrastructure.

---

## Status & roadmap

| Phase | Status | Deliverable |
|---|---|---|
| 0 | ✅ | Repository scaffold, monorepo layout, license, docs skeleton |
| 1 | ✅ | Core ingester (FastAPI) + PostgreSQL schema + SHA-256 hash chain with break detection |
| 2 | ✅ | `AnchorBackend` interface + Hyperledger Fabric reference implementation |
| 3 | ✅ | Python SDK — `pip install langledger` — LangChain / LangGraph callback, OpenAI wrapper, Claude Agent SDK hook, `@observe` decorator |
| 4 | ✅ | Hedera Consensus Service adapter + Ethereum L2 adapter (Base / Optimism via `web3.py`) |
| 5 | ✅ | Public auditor portal — React + Vite, no-login proof reconstruction |
| 6 | 🚧 | Periodic Merkle-root anchoring service (batch roots → public chain) |
| 7 | ✅ | Production hardening: API-key auth, slowapi rate limiting, structured error envelope, anchor reconciliation worker, GitHub Actions CI, Helm chart, `DEPLOY.md` |

Legend: ✅ shipped · 🚧 planned

---

## Key features

- **Pluggable anchor backend.** Three first-party adapters behind a single `AnchorBackend` interface: Hyperledger Fabric (permissioned, default), Hedera Consensus Service (public, sub-cent per event), Ethereum L2 (public, smart-contract verifiable). Swap by config; the ingester doesn't care.
- **Python SDK with four first-class integrations.** `pip install langledger` ships a LangChain / LangGraph callback, an OpenAI SDK wrapper, a Claude Agent SDK hook, and an `@observe` decorator. Drop in front of any pipeline with one line.
- **Public auditor portal.** Third-party verifiers paste an event ID into a no-login React UI and see the full proof chain: payload hash, chain hash, anchor backend, and on-chain anchor receipt.
- **Production-hardened ingester.** API-key auth, per-tenant slowapi rate limiting, structured error envelope (`{error: {code, message, request_id}}`), Alembic migrations, OTLP receiver, OpenTelemetry trace propagation (trace IDs are OTel 32-hex strings, not UUIDs).
- **Anchor reconciliation worker.** Background task that retries `pending` and `failed` anchor writes with exponential backoff, so a transient chain outage never drops integrity guarantees.
- **One-command deploy.** `make up` for local dev; Helm chart + `docs/DEPLOY.md` for production Kubernetes.
- **MIT-licensed.** Fork it, audit it, self-host it. No SaaS lock-in, no per-event pricing.

---

## Quick start

**Prerequisites**

- Docker + Docker Compose v2
- Python 3.12 + [`uv`](https://github.com/astral-sh/uv)
- Node 20 + pnpm (for the auditor portal)
- `make`

**Boot the stack**

```bash
git clone https://github.com/CrimsonSithira/langledger-v2.git
cd langledger-v2
make setup        # install deps, create .env, prep SDK + portal
make up           # docker compose up — Postgres + ingester + portal
make migrate      # apply Alembic migrations
```

**Verify the ingester is healthy**

```bash
curl http://localhost:8080/health
# {"status":"ok","db":"ok","anchor_backend":"null"}
```

**Emit your first event**

```bash
curl -X POST http://localhost:8080/v1/events \
  -H "Content-Type: application/json" \
  -H "X-API-Key: dev-key" \
  -d '{
    "tenant_id": "demo",
    "trace_id": "4bf92f3577b34da6a3ce929d0e0e4736",
    "span_id":  "00f067aa0ba902b7",
    "event_type": "agent_decision",
    "model_name": "claude-opus-4.5",
    "input_payload":  {"prompt": "Summarize this medical record"},
    "output_payload": {"completion": "Patient presents with..."}
  }'
# → { "id": "...", "payload_hash": "...", "chain_hash": "...", "anchor_status": "pending" }
```

**Verify it publicly**

```bash
curl http://localhost:8080/public/verify/<event_id>
```

…or open the auditor portal at <http://localhost:5173>, paste the event ID, see the full proof chain rendered.

> **Note on trace IDs.** `trace_id` is an OpenTelemetry 32-character lowercase hex string (not a UUID). `span_id` is a 16-character hex string. This matches the W3C Trace Context spec and means LangLedger drops in cleanly behind any OTLP-emitting LLM pipeline.

---

## Quick SDK demo

Install:

```bash
pip install langledger
```

Wrap any function with `@observe` — sync or async, it auto-detects:

```python
from openai import OpenAI
from langledger import LangledgerClient, observe

ll = LangledgerClient(url="http://localhost:8080", api_key="dev-key")
openai_client = OpenAI()

@observe(ll, event_type="llm_call", model_name="gpt-4o-mini", tenant_id="demo")
def summarize(text: str) -> str:
    resp = openai_client.chat.completions.create(
        model="gpt-4o-mini",
        messages=[{"role": "user", "content": f"Summarize: {text}"}],
    )
    return resp.choices[0].message.content

summary = summarize("LangLedger gives LLM apps cryptographic audit receipts.")
# → A LangLedger event is emitted with the args, return value, latency,
#   and an OTel-style trace/span ID. Verify it at /public/verify/<event_id>.
```

Or wrap the OpenAI client itself for zero-touch auditing of every `chat.completions.create()`:

```python
from openai import OpenAI
from langledger import LangledgerClient
from langledger.integrations.openai import wrap

ll = LangledgerClient(url="http://localhost:8080", api_key="dev-key")
client = wrap(OpenAI(), ll, tenant_id="demo")
# Every call audited transparently from here on.
```

Other integrations: `langledger.integrations.langchain.LangledgerCallback` (works for both LangChain chains and LangGraph nodes) and `langledger.integrations.claude_agent` for the Claude Agent SDK.

---

## How it works

```mermaid
flowchart TB
    subgraph Apps["LLM Applications"]
        A1[LangChain / LangGraph]
        A2[OpenAI SDK]
        A3[Claude Agent SDK]
        A4["@observe decorator"]
    end

    subgraph SDK["langledger Python SDK"]
        S1[Callbacks + Wrappers]
        S2[Hash-chain client]
    end

    subgraph Ingester["Ingester (FastAPI)"]
        I1[POST /v1/events]
        I2[OTLP receiver]
        I3[Auth + rate limit]
        I4[Hash-chain builder<br/>SHA-256 payload + prev]
    end

    subgraph Storage["Postgres 16"]
        DB[(Hash-chained events<br/>per-tenant)]
    end

    subgraph Anchors["Pluggable AnchorBackend"]
        AN1[Hyperledger Fabric]
        AN2[Hedera HCS]
        AN3[Ethereum L2 — Base / Optimism]
    end

    subgraph Workers["Background workers"]
        W1[Anchor reconciler<br/>retry pending + failed]
    end

    subgraph Verify["Verification"]
        V1[GET /public/verify/{id}]
        V2[Auditor Portal<br/>React + Vite, no-login]
    end

    A1 --> S1
    A2 --> S1
    A3 --> S1
    A4 --> S2
    S1 --> I1
    S2 --> I1
    I1 --> I3
    I2 --> I3
    I3 --> I4
    I4 --> DB
    I4 --> AN1
    I4 --> AN2
    I4 --> AN3
    W1 -.retry.-> AN1
    W1 -.retry.-> AN2
    W1 -.retry.-> AN3
    DB --> V1
    AN1 -.proof.-> V1
    AN2 -.proof.-> V1
    AN3 -.proof.-> V1
    V1 --> V2
```

**Event flow.**

1. An LLM call enters via SDK integration, raw REST (`POST /v1/events`), or OTLP.
2. The ingester authenticates the API key, applies per-tenant rate limits, and validates the schema.
3. It computes `payload_hash = SHA-256(canonical_json(payload))` and `chain_hash = SHA-256(payload_hash || prev_chain_hash)`.
4. The event is dual-written: PostgreSQL (queryable hot path) and the configured anchor backend.
5. If the anchor write is pending or fails, the reconciliation worker retries with exponential backoff.
6. Auditors verify any event via the public portal — no login, no API key — which reconstructs the chain link, fetches the anchor receipt, and renders the proof.

---

## Tech stack

| Component | Technology |
|---|---|
| Ingester | Python 3.12 + FastAPI + Pydantic v2 + SQLAlchemy 2.0 |
| Database | PostgreSQL 16 + Alembic migrations |
| Auth | API-key header (`X-API-Key`) + slowapi per-tenant rate limit |
| Anchor — Fabric | Go chaincode + Python adapter via REST gateway |
| Anchor — Hedera | `hedera-sdk-python` → Hedera Consensus Service |
| Anchor — Ethereum L2 | `web3.py` → Base / Optimism + Solidity contract in `anchors/ethl2/contracts/` |
| Reconciler | Async background task in the ingester process |
| SDK | Python 3.10+ — LangChain / LangGraph callback, OpenAI wrapper, Claude Agent SDK hook, `@observe` |
| Auditor portal | React 18 + Vite + TypeScript (no-login, CORS-locked to ingester) |
| Orchestration | Docker Compose (dev) · Helm chart in `infra/helm/langledger/` (prod) |
| CI | GitHub Actions — lint, unit, integration, build, Helm-lint |

---

## Tests

158 tests passing across three layers (`make test`):

| Suite | Count |
|---|---|
| Ingester unit (hashchain, models, adapter contracts) | 52 |
| Ingester integration (pipeline, auth, rate limit, reconciler, public verify) | 32 |
| SDK unit + integration (canonicalize, client, decorator, all 4 framework integrations) | 71 |
| SDK e2e against a live ingester | 3 |
| **Total** | **158** |

GitHub Actions runs the full suite on every PR (`.github/workflows/ci.yml`).

---

## Production deploy

For Kubernetes-based production deploys see **[`docs/DEPLOY.md`](docs/DEPLOY.md)**. The Helm chart lives in **[`infra/helm/langledger/`](infra/helm/langledger/)** and ships:

- HPA-scaled stateless ingester Deployment
- Auditor portal as a static nginx Deployment, CORS-locked to the ingester
- Externalised Postgres connection (managed RDS / Cloud SQL recommended)
- Anchor-backend secret wiring for Fabric / Hedera / Ethereum L2
- Ingress for `api.langledger.example.com` and `verify.langledger.example.com`

Quick install:

```bash
helm upgrade --install langledger infra/helm/langledger \
  --namespace langledger --create-namespace \
  -f my-values.yaml
```

---

## Repository layout

```
langledger-v2/
├── services/ingester/    # FastAPI app, hash chain, reconciler, routers, migrations
├── anchors/              # common/ interface + fabric/ hedera/ ethl2/ adapters
├── sdk/python/           # langledger pip package + 4 framework integrations + tests
├── auditor-portal/       # React + Vite no-login verification UI
├── dashboard/            # Operator UI (lighter use, optional)
├── infra/
│   ├── docker/           # docker-compose dev stack
│   └── helm/langledger/  # production Helm chart
├── docs/
│   ├── ARCHITECTURE.md   # design overview
│   ├── DEPLOY.md         # production deploy guide
│   ├── SECURITY.md       # threat model
│   ├── adr/              # architecture decision records
│   └── specs/            # event schema, anchor interface
├── .github/workflows/    # CI + release
└── tests/                # cross-component e2e
```

---

## Comparison

LangLedger v2's position against adjacent projects, with capabilities re-checked against what's actually shipped:

| Capability | LangLedger v2 | ChainProof | Rubric Protocol | GuardianChain | AgentTraceHQ | SealVera | HDK |
|---|---|---|---|---|---|---|---|
| Pluggable anchor backend (≥3 chains) | ✅ Fabric · Hedera · Eth L2 | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| Open-source under MIT | ✅ | ❌ SaaS | partial | ❌ | ❌ | ❌ enterprise | partial |
| Python SDK with framework integrations | ✅ 4 integrations | ❌ | partial | ❌ | ✅ 1 | ❌ | ❌ |
| Public no-auth auditor portal | ✅ | ❌ | ❌ | partial | ❌ | ❌ | ❌ |
| Full production hardening (auth + rate limit + Helm + CI) | ✅ | ✅ closed-source | ❌ | ❌ | partial | ✅ closed-source | ❌ |
| Periodic Merkle-root anchoring | 🚧 Phase 6 | ❌ | ❌ | ✅ | ❌ | ✅ | ❌ |

(Best-effort comparison based on publicly available materials.)

---

## Compliance

LangLedger v2 is designed against three regulatory frames:

- **EU AI Act — Article 12 (Logging).** High-risk AI systems must automatically record events sufficient for post-hoc traceability. Article 12 enforcement begins **August 2, 2026**. LangLedger's append-only hash chain, retention policy, and exportable audit bundles target this requirement.
- **SOC 2 — CC7.2 / CC7.3.** Monitoring controls require evidence that logs are tamper-evident. The hash chain + on-chain anchor pattern produces auditor-ready cryptographic evidence without requiring trust in the operator.
- **FINRA Rule 4511 / SEC 17a-4.** While LangLedger is not itself a SEC 17a-4 storage system, its anchor-to-public-chain pattern is a recognised complementary integrity control in recent fintech audit frameworks.

Compliance mapping detail: [`docs/specs/`](docs/specs/) and [`docs/SECURITY.md`](docs/SECURITY.md).

---

## Contributing

Contributions welcome. Good places to start:

- Additional anchor backends (Solana, Polygon, IPFS-backed)
- Additional SDK integrations (LlamaIndex, Haystack, Vercel AI SDK)
- Phase 6 — periodic Merkle-root anchoring worker
- Compliance mapping review, particularly EU AI Act Article 12

See [`CONTRIBUTING.md`](CONTRIBUTING.md).

---

## License

MIT — see [`LICENSE`](LICENSE).

The MIT choice is deliberate: regulated industries should be able to fork, audit, and self-host their compliance infrastructure without legal friction.

---

## Author

**CrimsonSithira** · [github.com/CrimsonSithira](https://github.com/CrimsonSithira)

LangLedger v2 is built toward the EU AI Act Article 12 enforcement window. Feedback, issues, and design critique very welcome.
