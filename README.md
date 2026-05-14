# LangLedger v2

**Tamper-evident audit logs for LLM applications.** Pluggable anchor backends, Python SDK, public verification.

![Status](https://img.shields.io/badge/status-Active%20Development-orange) ![Phase](https://img.shields.io/badge/phase-0%20Scaffold-blue) ![License](https://img.shields.io/badge/license-MIT-green) ![Python](https://img.shields.io/badge/python-3.12-blue)

> 🚧 **v2 Active Development — Phase 0 (Scaffold)**
>
> LangLedger v2 is being designed and built in the open. APIs, schemas, and architecture
> are subject to change until Phase 7 (Production Hardening). Not yet runnable end-to-end.

---

## Why LangLedger v2

LLM applications are entering regulated industries — finance, healthcare, legal, and public-sector
deployments where the question "what did the model actually say, and can you prove it wasn't
tampered with?" is no longer optional. The **EU AI Act Article 12** (logging obligations for
high-risk AI systems) becomes enforceable on **August 2, 2026**, requiring providers to maintain
automatically generated logs of system events with sufficient integrity to enable post-hoc audit.

Existing observability platforms (Langfuse, LangSmith, Phoenix) are excellent at debugging and
analytics, but their logs live in a mutable database controlled by the operator — which is
exactly what regulators and third-party auditors are no longer willing to accept on faith.

**LangLedger v2 plugs into your existing observability stack and gives each event a cryptographic
receipt anchored to an immutable ledger of your choice** — permissioned (Hyperledger Fabric),
public low-cost (Hedera Consensus Service), or public smart-contract (Ethereum L2). Auditors
verify any event via a public portal without touching your infrastructure.

---

## Key Features

- **Pluggable anchor backend.** Hyperledger Fabric (permissioned, default), Hedera Consensus
  Service (public, sub-cent per event), or Ethereum L2 — Base / Optimism (public, smart-contract
  verifiable). Most competing platforms hard-code a single chain; LangLedger v2 treats the anchor
  as an adapter interface.
- **Python SDK with first-class framework integrations.** `pip install langledger` ships
  LangChain and LlamaIndex callbacks, an OpenAI SDK wrapper, an OTLP exporter, and a
  decorator-based API. Drop it in front of any existing pipeline with one line.
- **Public auditor portal.** Third-party verifiers — regulators, customers, internal audit —
  paste an event ID into a no-login web UI and see the full proof chain: payload hash, chain
  hash, Merkle inclusion proof, and on-chain anchor transaction.
- **Periodic Merkle-root anchoring.** Even when running on a private Fabric network the operator
  controls, a Merkle root of recent events is periodically published to a public chain
  (Hedera HCS by default). This means the operator cannot rewrite history without producing a
  publicly visible contradiction.
- **EU AI Act Article 12 framing.** Schema, retention policy, and exportable audit bundles are
  designed around the specific log-content requirements regulators are converging on.
- **MIT-licensed and self-hostable.** Single `docker-compose up` to run the full stack on your
  own infrastructure. No SaaS lock-in, no per-event pricing.

---

## Architecture

```mermaid
flowchart TB
    subgraph Sources["LLM Application Sources"]
        A1[LangChain App]
        A2[LlamaIndex App]
        A3[Raw OpenAI SDK]
        A4[OTLP Exporter]
        A5[Langfuse / LangSmith Webhook]
    end

    subgraph SDK["langledger Python SDK"]
        S1[Callbacks]
        S2[Decorators]
        S3[OTLP Bridge]
    end

    subgraph Ingester["Ingester Service - FastAPI"]
        I1[REST /events]
        I2[OTLP Receiver]
        I3[Hash Chain Builder<br/>SHA-256 payload + prev]
        I4[Validator]
    end

    subgraph Storage["Storage Layer"]
        DB[(PostgreSQL 16<br/>hot path, queries)]
    end

    subgraph Anchors["Pluggable Anchor Backends"]
        AN1[Hyperledger Fabric<br/>chaincode + FireFly]
        AN2[Hedera HCS<br/>hedera-sdk-python]
        AN3[Ethereum L2<br/>Base / Optimism via web3.py]
    end

    subgraph Merkle["Merkle Anchor Service"]
        M1[Batch builder]
        M2[Public chain publisher<br/>Hedera HCS]
    end

    subgraph UI["User Interfaces"]
        U1[Operator Dashboard<br/>React + Vite]
        U2[Public Auditor Portal<br/>React + Vite, no-login]
    end

    A1 --> S1
    A2 --> S1
    A3 --> S2
    A4 --> S3
    A5 --> I1
    S1 --> I1
    S2 --> I1
    S3 --> I2
    I1 --> I4
    I2 --> I4
    I4 --> I3
    I3 --> DB
    I3 --> AN1
    I3 --> AN2
    I3 --> AN3
    DB --> M1
    M1 --> M2
    DB --> U1
    DB --> U2
    AN1 -.proof.-> U2
    AN2 -.proof.-> U2
    AN3 -.proof.-> U2
    M2 -.public root.-> U2
```

**Event flow.**

1. An LLM call enters via SDK callback, raw REST, OTLP, or a Langfuse/LangSmith webhook.
2. The ingester computes `payload_hash = SHA-256(canonical_json)` and
   `chain_hash = SHA-256(payload_hash || prev_chain_hash)`.
3. The event is dual-written: PostgreSQL (for queryable hot path) and the selected anchor
   backend (for immutability).
4. Periodically, the Merkle Anchor Service builds a Merkle tree over a batch of recent events
   and publishes the root to a public chain — providing a public commitment even for fully
   private deployments.
5. Auditors verify any event by entering its ID into the public portal, which reconstructs the
   chain link and validates the on-chain anchor.

---

## Tech Stack

| Component | Technology |
|---|---|
| Ingester | Python 3.12 + FastAPI + Pydantic v2 |
| Database | PostgreSQL 16 |
| Anchor — Fabric | Go chaincode + Hyperledger FireFly |
| Anchor — Hedera | `hedera-sdk-python` → Hedera Consensus Service |
| Anchor — Ethereum L2 | `web3.py` → Base / Optimism |
| Merkle Anchor Service | Python 3.12 (worker) |
| SDK | Python 3.10+ (Phase 3) · JavaScript / TypeScript (later) |
| Operator Dashboard | React 18 + Vite + TypeScript |
| Public Auditor Portal | React 18 + Vite + TypeScript |
| Orchestration | Docker Compose (dev) · Helm / Kubernetes (prod, Phase 7) |
| Observability | OpenTelemetry + Prometheus + Grafana |

---

## Roadmap

Each phase ships an independently usable slice. Phases are ordered for dependency, not strict
calendar time — Phase 3 and Phase 4 can move in parallel once Phase 2 lands.

| Phase | Status | Deliverable |
|---|---|---|
| 0 | ✅ | Repository scaffold, monorepo layout, license, docs skeleton, CI bones |
| 1 | 🚧 | Core ingester (FastAPI) + PostgreSQL schema + SHA-256 hash chain with chain-break detection |
| 2 | 🚧 | Anchor backend abstraction (`AnchorAdapter` interface) + Fabric reference implementation |
| 3 | 🚧 | Python SDK — `pip install langledger` — LangChain callback, LlamaIndex callback, OpenAI wrapper, OTLP exporter |
| 4 | 🚧 | Hedera Consensus Service adapter + Ethereum L2 adapter (Base / Optimism) |
| 5 | 🚧 | Public auditor portal — no-login verification UI with proof reconstruction |
| 6 | 🚧 | Periodic Merkle-root anchoring service publishing batch roots to Hedera HCS |
| 7 | 🚧 | Multi-tenancy, RBAC, key rotation, Helm charts, production hardening, 1.0 release |

Legend: ✅ in progress this milestone · 🚧 planned

Roadmap detail and design docs live in [`docs/`](./docs).

---

## Quick Start

> ⚠️ **Phase 0 caveat.** The repo is scaffold-only today. The commands below describe the
> intended developer experience once Phase 1 lands; they will not produce a working stack yet.

**Prerequisites** (planned)

- Docker + Docker Compose v2
- Python 3.12
- Node 20 + pnpm (for the dashboards)
- `make`

**Boot the stack** (planned)

```bash
git clone https://github.com/CrimsonSithira/langledger-v2.git
cd langledger-v2
make setup    # install Python deps, generate dev keys, seed PostgreSQL
make up       # docker-compose up — Postgres, ingester, dashboards
```

**Emit your first event** (planned)

```python
from langledger import LangLedger

ll = LangLedger(endpoint="http://localhost:8080", api_key="dev")

ll.log_event({
    "model": "claude-opus-4.5",
    "prompt": "Summarize this medical record...",
    "completion": "The patient presents with...",
    "user_id": "doc_42",
})
```

**Verify it** (planned)

Open `http://localhost:5173` (auditor portal), paste the event ID, see the full proof chain.

---

## Repository Layout

```
langledger-v2/
├── services/         # ingester, merkle-anchor worker
├── anchors/          # fabric/, hedera/, ethereum/ adapter implementations
├── sdk/              # python/ (Phase 3), js/ (later)
├── dashboard/        # operator UI (React + Vite)
├── auditor-portal/   # public verification UI (React + Vite)
├── infra/            # docker-compose, Helm charts (Phase 7)
├── docs/             # architecture, ADRs, compliance mapping
├── scripts/          # dev tooling
└── tests/            # integration + end-to-end suites
```

---

## Compliance

LangLedger v2 is designed against the specific log-integrity expectations of three regulatory
frames.

**EU AI Act — Article 12 (Logging).** High-risk AI systems must automatically record events
sufficient for post-hoc traceability over the system's lifecycle. Enforcement window for
Article 12 obligations on general-purpose AI providers begins **August 2, 2026**. LangLedger
v2's append-only chain, retention policies, and exportable audit bundles target this
requirement.

**SOC 2 — Common Criteria CC7.2 & CC7.3.** System monitoring and incident response require
evidence that logs are protected from unauthorized modification. The hash chain + on-chain
anchor pattern produces auditor-ready cryptographic evidence that satisfies the "logs are
tamper-evident" control objective without trusting the operator.

**FINRA Rule 4511 / SEC 17a-4.** Broker-dealers must preserve electronic records in
non-rewriteable, non-erasable form (WORM). While LangLedger v2 is not itself a SEC 17a-4
compliant storage system, its anchor-to-public-chain pattern provides a complementary
integrity guarantee that has been recognized in recent fintech audit frameworks.

Compliance mapping documents live in [`docs/compliance/`](./docs/compliance) and will be
populated alongside Phase 1.

---

## Comparison

LangLedger v2's position against adjacent projects in the LLM audit space:

| Capability | LangLedger v2 | ChainProof | Rubric Protocol | GuardianChain | AgentTraceHQ | SealVera | HDK |
|---|---|---|---|---|---|---|---|
| Pluggable anchor backend | ✅ (3 backends) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| Python SDK w/ framework callbacks | ✅ (planned) | ❌ | partial | ❌ | ✅ | ❌ | ❌ |
| Public auditor portal | ✅ (planned) | ❌ | ❌ | partial | ❌ | ❌ | ❌ |
| Self-hostable (OSS) | ✅ MIT | ❌ SaaS | partial | ❌ | ❌ | ❌ enterprise | partial |
| Public-chain Merkle root | ✅ (planned) | ❌ | ❌ | ✅ | ❌ | ✅ | ❌ |

(Comparison is best-effort as of project start and based on publicly available materials.)

---

## Contributing

Contributions are welcome once Phase 1 lands and the core schema stabilizes. Until then, the
most useful contributions are:

- Design feedback on the `AnchorAdapter` interface (issues tagged `design`)
- Compliance mapping review — particularly EU AI Act Article 12 specifics
- Real-world LLM observability schema requirements you'd like covered

See [`docs/CONTRIBUTING.md`](./docs/CONTRIBUTING.md) for the full guide (Phase 1).

---

## License

MIT — see [`LICENSE`](./LICENSE).

The MIT choice is deliberate: regulated industries should be able to fork, audit, and
self-host their compliance infrastructure without legal friction.

---

## Author

**CrimsonSithira** · [github.com/CrimsonSithira](https://github.com/CrimsonSithira)

LangLedger v2 is a clean-slate design building toward the EU AI Act Article 12 enforcement
window. Feedback, issues, and design critique very welcome — the further this gets reviewed
before Phase 2 freezes the anchor interface, the better.
