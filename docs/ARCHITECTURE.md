# LangLedger v2 — Architecture

> Canonical reference for the tamper-proof audit platform for LLM applications.
> Audience: engineers implementing the system from scratch.

---

## 1. System Overview

LangLedger v2 captures every meaningful event in an LLM application (LLM calls, tool calls, agent decisions, retrievals, embeddings, human approvals) and writes them into a **tamper-evident, cryptographically chained ledger** backed by both a PostgreSQL system-of-record and an external **anchor backend** (Hyperledger Fabric, Hedera HCS, or an Ethereum L2). Tamper-evidence is enforced by **four independent integrity layers**, the outermost of which (a periodic Merkle root published to a public chain) defends against operator collusion. Auditors verify any event through a public, redacted endpoint — they never need to trust the operator.

### 1.1 High-level architecture

```mermaid
flowchart LR
    subgraph App["LLM Application"]
        SDK["Python SDK<br/>(@observe, LangChainCallback)"]
        OTLP["OTLP Collector<br/>(spans → events)"]
        REST["Direct REST"]
    end

    subgraph Ingester["services/ingester (FastAPI)"]
        API["/v1/events POST"]
        HASH["Canonical hash + chain link"]
        WRITER["PG writer"]
        ANCHOR_DISP["Anchor dispatcher"]
    end

    subgraph PG["PostgreSQL (System of Record)"]
        EVENTS[("events")]
        CHAIN[("hash_chain")]
        ANCHRECS[("anchor_records")]
        MROOTS[("merkle_anchors")]
    end

    subgraph AnchorBackends["Anchor Backends (pluggable)"]
        FABRIC["Hyperledger Fabric<br/>(permissioned)"]
        HEDERA["Hedera HCS<br/>(public)"]
        ETHL2["Ethereum L2<br/>(Base/Optimism, public)"]
    end

    subgraph Batcher["services/anchor-batcher"]
        MERKLE["Merkle root every N min"]
    end

    subgraph PublicChain["PUBLIC Chain (Hedera HCS default)"]
        TOPIC[("HCS Topic: Merkle roots")]
    end

    subgraph UIs["Frontends"]
        DASH["dashboard/<br/>(operator, authenticated)"]
        PORTAL["auditor-portal/<br/>(public, redacted)"]
    end

    SDK --> API
    OTLP --> API
    REST --> API
    API --> HASH --> WRITER
    WRITER --> EVENTS
    WRITER --> CHAIN
    WRITER --> ANCHOR_DISP
    ANCHOR_DISP --> FABRIC
    ANCHOR_DISP --> HEDERA
    ANCHOR_DISP --> ETHL2
    FABRIC --> ANCHRECS
    HEDERA --> ANCHRECS
    ETHL2 --> ANCHRECS

    Batcher -- "reads unanchored events" --> EVENTS
    Batcher -- "writes root" --> TOPIC
    Batcher -- "stores receipt" --> MROOTS

    DASH --> API
    PORTAL --> API
    API -. "redacted verify" .-> PORTAL
```

### 1.2 The four layers of integrity

| # | Layer | Defends against | Storage | Verification |
|---|-------|----------------|---------|--------------|
| 1 | **Content hash** (`payload_hash`) | Field-level tampering after the fact | `events.payload_hash` (PG) | Recompute hash from stored fields, compare |
| 2 | **PG chain link** (`chain_hash`) | Reordering, deletion, insertion of events | `hash_chain` (PG) | Walk chain: `H[i] = SHA256(H[i-1] \|\| payload_hash[i])` |
| 3 | **Anchor backend on-chain hash** | Operator-side PG rewrite (DB-only attack) | Fabric / Hedera HCS / EthL2 | Native query against backend, compare hash |
| 4 | **Periodic Merkle root on a PUBLIC chain** | Operator + anchor collusion (permissioned-backend attack) | Hedera HCS topic (default) | Recompute leaf, walk inclusion proof, compare root |

Layer 4 is the **trust-minimizing layer**. Layers 1–3 require trusting either the operator (PG) or the anchor consortium (Fabric). Layer 4 anchors a Merkle root to a permissionless public chain where the operator has no write privileges beyond paying the fee. An auditor with only `(event_content, inclusion_proof, public_chain_record)` can verify integrity *without* contacting the operator.

When the anchor backend is **already public** (Hedera or EthL2), Layer 3 and Layer 4 partially collapse — but Layer 4 still adds *batching efficiency* (one tx per N events) and *uniform verification UX* across backends.

---

## 2. Data Model

### 2.1 `CanonicalEvent` (Pydantic v2)

```python
from datetime import datetime
from decimal import Decimal
from enum import Enum
from uuid import UUID
from pydantic import BaseModel, Field

class EventType(str, Enum):
    LLM_CALL = "llm_call"
    TOOL_CALL = "tool_call"
    AGENT_DECISION = "agent_decision"
    RETRIEVAL = "retrieval"
    EMBEDDING = "embedding"
    HUMAN_APPROVAL = "human_approval"

class CanonicalEvent(BaseModel):
    event_id: UUID
    trace_id: str                # OTel hex (32 chars) — max_length=128
    span_id: str                 # OTel hex (16 chars) — max_length=128
    parent_span_id: str | None = None  # OTel hex (16 chars) — max_length=128
    event_type: EventType
    timestamp: datetime          # UTC, microsecond precision
    model_name: str | None = None
    tenant_id: str
    input_payload: dict          # arbitrary JSON
    output_payload: dict         # arbitrary JSON
    metadata: dict = Field(default_factory=dict)

    # Operational metrics — NOT part of the integrity guarantee
    cost_usd: Decimal | None = None
    latency_ms: int | None = None

    model_config = {"json_encoders": {Decimal: str}, "frozen": True}
```

Notes:
- `frozen=True` — once constructed, the event is immutable in process.
- `cost_usd` and `latency_ms` are deliberately excluded from `payload_hash` (see §3.2). They can be updated later (e.g., post-billing reconciliation) without breaking the chain.
- `metadata` is a free-form dict but is capped (see §10).
- `trace_id`, `span_id`, `parent_span_id` are **OpenTelemetry hex strings** (`str`, max 128 chars), not UUIDs. OTel uses 32-hex-char trace IDs and 16-hex-char span IDs; we accept anything up to 128 chars so OTel-shaped IDs from arbitrary tracers pass through unchanged. Only `event_id` remains a UUID v4.

### 2.2 PostgreSQL schema

```sql
-- ============================================================
-- events: canonical event content + payload_hash
-- ============================================================
CREATE TABLE events (
    event_id          UUID PRIMARY KEY,
    trace_id          TEXT NOT NULL,   -- OTel hex (≤128 chars), NOT a UUID
    span_id           TEXT NOT NULL,   -- OTel hex (≤128 chars), NOT a UUID
    parent_span_id    TEXT,            -- OTel hex (≤128 chars), NOT a UUID
    event_type        TEXT NOT NULL,
    timestamp         TIMESTAMPTZ(6) NOT NULL,
    model_name        TEXT,
    tenant_id         TEXT NOT NULL,
    input_payload     JSONB NOT NULL,
    output_payload    JSONB NOT NULL,
    metadata          JSONB NOT NULL DEFAULT '{}'::jsonb,
    cost_usd          NUMERIC(20, 10),
    latency_ms        INTEGER,
    payload_hash      CHAR(64) NOT NULL,    -- hex SHA256
    received_at       TIMESTAMPTZ(6) NOT NULL DEFAULT now()
);

CREATE INDEX idx_events_trace_span    ON events (trace_id, span_id);
CREATE INDEX idx_events_tenant_time   ON events (tenant_id, timestamp DESC);
CREATE INDEX idx_events_tenant_type   ON events (tenant_id, event_type);

-- ============================================================
-- hash_chain: per-tenant append-only chain
-- ============================================================
CREATE TABLE hash_chain (
    tenant_id         TEXT NOT NULL,
    chain_index       BIGINT NOT NULL,
    event_id          UUID NOT NULL REFERENCES events(event_id),
    payload_hash      CHAR(64) NOT NULL,
    prev_chain_hash   CHAR(64) NOT NULL,
    chain_hash        CHAR(64) NOT NULL,
    created_at        TIMESTAMPTZ(6) NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, chain_index)
);

CREATE UNIQUE INDEX idx_hash_chain_event ON hash_chain (event_id);
CREATE INDEX idx_hash_chain_index        ON hash_chain (chain_index);

-- ============================================================
-- anchor_records: per-event, per-backend anchor receipts
-- ============================================================
CREATE TABLE anchor_records (
    event_id            UUID NOT NULL REFERENCES events(event_id),
    backend             TEXT NOT NULL,        -- 'fabric' | 'hedera' | 'ethl2'
    transaction_id      TEXT,
    block_number        BIGINT,               -- nullable for HCS
    sequence_number     BIGINT,               -- nullable for EthL2 / Fabric
    anchored_hash       CHAR(64) NOT NULL,
    anchored_at         TIMESTAMPTZ(6),
    gas_cost            NUMERIC(30, 18),      -- nullable for Fabric / HCS
    status              TEXT NOT NULL,        -- 'pending' | 'confirmed' | 'failed'
    retry_count         INTEGER NOT NULL DEFAULT 0,
    last_error          TEXT,
    raw_receipt         JSONB,                -- full backend response
    PRIMARY KEY (event_id, backend)
);

CREATE INDEX idx_anchor_status ON anchor_records (status, backend);

-- ============================================================
-- merkle_anchors: roots published to the PUBLIC chain (Layer 4)
-- ============================================================
CREATE TABLE merkle_anchors (
    anchor_id            BIGSERIAL PRIMARY KEY,
    tenant_id            TEXT NOT NULL,
    root_hash            CHAR(64) NOT NULL,
    public_backend       TEXT NOT NULL,                 -- 'hedera' | 'ethl2'
    hcs_topic_id         TEXT,
    hcs_sequence_number  BIGINT,
    eth_tx_hash          TEXT,
    eth_block_number     BIGINT,
    consensus_timestamp  TIMESTAMPTZ(6),
    event_count          INTEGER NOT NULL,
    first_chain_index    BIGINT NOT NULL,
    last_chain_index     BIGINT NOT NULL,
    created_at           TIMESTAMPTZ(6) NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, last_chain_index)
);

CREATE INDEX idx_merkle_tenant_range
    ON merkle_anchors (tenant_id, first_chain_index, last_chain_index);
```

### 2.3 Required indexes

| Table | Index | Reason |
|-------|-------|--------|
| `events` | `(trace_id, span_id)` | Trace reconstruction in dashboard |
| `events` | `(tenant_id, timestamp DESC)` | Tenant timeline + retention scans |
| `hash_chain` | `(chain_index)` | Chain walk during verification |
| `hash_chain` | `(event_id)` UNIQUE | Layer-2 lookup from event |
| `anchor_records` | `(status, backend)` | Retry worker scans for `status='pending'` |
| `merkle_anchors` | `(tenant_id, first_chain_index, last_chain_index)` | Inclusion-proof lookup for a given event |

---

## 3. Deterministic Hashing

Tamper-evidence requires that any honest implementation, given the same logical event, produce the **exact same bytes** for hashing. We achieve this with strict canonicalization.

### 3.1 Canonical JSON rules

| Type | Rule |
|------|------|
| `Decimal` | `Decimal.normalize()` → `str()`. E.g. `Decimal("0.10000") → "0.1"`, `Decimal("1E+2") → "100"`. |
| `datetime` | Always UTC. Format: `%Y-%m-%dT%H:%M:%S.%fZ` (microsecond precision, literal `Z` suffix, no `+00:00`). |
| `UUID` | Lowercase, hyphenated, RFC 4122 (`str(uuid)`). |
| `dict` | `json.dumps(obj, sort_keys=True, separators=(',', ':'), ensure_ascii=False)` — keys sorted lexicographically, no whitespace, **`ensure_ascii=False` is canonical** so non-ASCII characters serialize as raw UTF-8 (not `\uXXXX` escapes). Both the server (`services/ingester/app/services/hashchain.py`) and SDK (`sdk/python/langledger/canonicalize.py`) MUST agree on this; if you change it, you fork the hash. |
| `str` | Stripped of leading/trailing whitespace (`s.strip()`). Inner whitespace preserved. |
| `None` | Preserved as JSON `null` (NOT coerced to `""` or omitted). |
| `bool` | JSON `true`/`false`. |
| `int` / `float` | Standard JSON. Floats are discouraged in payloads; prefer Decimal or string. |
| Nested containers | Recursively canonicalized before serialization. |

Reference implementation:

```python
import json
from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID

def _canon(v):
    if v is None or isinstance(v, bool):
        return v
    if isinstance(v, Decimal):
        return str(v.normalize())
    if isinstance(v, datetime):
        if v.tzinfo is None:
            raise ValueError("naive datetime forbidden")
        v = v.astimezone(timezone.utc)
        return v.strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"
    if isinstance(v, UUID):
        return str(v)
    if isinstance(v, str):
        return v.strip()
    if isinstance(v, dict):
        return {k: _canon(v[k]) for k in sorted(v.keys())}
    if isinstance(v, list):
        return [_canon(x) for x in v]
    if isinstance(v, (int, float)):
        return v
    raise TypeError(f"un-canonicalizable: {type(v)}")

def canonical_json(obj: dict) -> str:
    return json.dumps(_canon(obj), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
```

### 3.2 Payload hash input

The canonical dict for `payload_hash` contains **exactly these keys, in this order** (order matters for human review even though sort_keys re-orders for serialization):

```python
HASH_FIELDS = [
    "event_id",
    "trace_id",
    "span_id",
    "parent_span_id",
    "event_type",
    "timestamp",
    "model_name",
    "tenant_id",
    "input_payload",
    "output_payload",
    "metadata",
]
# EXCLUDED on purpose: cost_usd, latency_ms
```

`cost_usd` and `latency_ms` are operational telemetry — they can drift (post-hoc cost reconciliation, clock skew correction) without invalidating the integrity claim about *what the model saw and produced*.

```python
import hashlib

def compute_payload_hash(event: CanonicalEvent) -> str:
    canon = {k: getattr(event, k) for k in HASH_FIELDS}
    s = canonical_json(canon)
    return hashlib.sha256(s.encode("utf-8")).hexdigest()
```

### 3.3 Chain hash

```python
GENESIS = "0" * 64

def compute_chain_hash(prev_chain_hash: str, payload_hash: str) -> str:
    return hashlib.sha256((prev_chain_hash + payload_hash).encode("utf-8")).hexdigest()
```

`||` is **string concatenation of hex digests**, NOT byte concatenation. This was chosen to keep the data flow grep-able in PG (you can copy two CHAR(64) fields out of psql and run `echo -n "${a}${b}" | sha256sum`).

### 3.4 Hash computation flow

```mermaid
sequenceDiagram
    participant Client
    participant Ingester
    participant PG
    participant Anchor

    Client->>Ingester: POST /v1/events (CanonicalEvent)
    Ingester->>Ingester: validate + canonicalize
    Ingester->>Ingester: payload_hash = SHA256(canonical_json)
    Ingester->>PG: SELECT chain_hash FROM hash_chain<br/>WHERE tenant_id=$1<br/>ORDER BY chain_index DESC LIMIT 1<br/>FOR UPDATE
    PG-->>Ingester: prev_chain_hash (or GENESIS)
    Ingester->>Ingester: chain_hash = SHA256(prev || payload_hash)
    Ingester->>PG: INSERT INTO events ...
    Ingester->>PG: INSERT INTO hash_chain ...
    PG-->>Ingester: COMMIT
    Ingester->>Anchor: write_hash(event_id, chain_hash, prev, tenant)
    Anchor-->>Ingester: AnchorReceipt (async via queue)
    Ingester-->>Client: 201 Created (event_id, payload_hash, chain_hash)
```

The `SELECT ... FOR UPDATE` on the tenant's chain tip is **mandatory** — it serializes appends per tenant. Without it, two concurrent inserts could read the same `prev_chain_hash` and produce a fork.

---

## 4. Anchor Backend Interface

### 4.1 Protocol

```python
from typing import Protocol
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

@dataclass(frozen=True)
class AnchorReceipt:
    backend: str                     # 'fabric' | 'hedera' | 'ethl2'
    transaction_id: str
    block_number: int | None         # ethl2
    sequence_number: int | None      # hedera HCS
    timestamp: datetime
    gas_cost: Decimal | None         # ethl2 only
    raw: dict                        # full backend response

@dataclass(frozen=True)
class AnchorRecord:
    event_id: str
    anchored_hash: str
    receipt: AnchorReceipt

@dataclass(frozen=True)
class AnchorHead:
    tenant_id: str
    last_event_id: str
    last_anchored_hash: str
    last_anchored_at: datetime

@dataclass(frozen=True)
class AnchorVerification:
    found: bool                      # was a record found on-chain at all?
    stored_hash: str | None          # the hash the chain has, or None if not found
    expected_hash: str               # what the caller said it should be
    match: bool                      # found AND stored_hash == expected_hash
    backend: str                     # 'fabric' | 'hedera' | 'ethl2' | 'none'

class AnchorBackend(Protocol):
    name: str  # 'fabric' | 'hedera' | 'ethl2' | 'none'

    async def write_hash(
        self,
        event_id: str,
        payload_hash: str,
        prev_hash: str,
        tenant_id: str,
    ) -> AnchorReceipt: ...

    async def get_hash(self, event_id: str, tenant_id: str) -> AnchorRecord | None: ...

    async def get_head(self, tenant_id: str) -> AnchorHead: ...

    async def verify(
        self, event_id: str, expected_hash: str, tenant_id: str
    ) -> AnchorVerification: ...

    async def healthcheck(self) -> bool: ...
```

`get_hash` and `verify` both take `tenant_id` because tenant-scoped backends (notably Fabric, which keys records by `(tenant_id, event_id)` and maintains a per-tenant `HEAD`) cannot look up an event by `event_id` alone. Backends with flat key spaces (e.g. EthL2 with `bytes32 indexed eventId`) may ignore the parameter.

`AnchorVerification` is intentionally minimal — `found` tells you whether anything was anchored, `match` tells you whether what's anchored is what we expected. The reference implementation in `services/ingester/app/models/anchor.py` is a Pydantic `BaseModel`; backends serialize through it.

### 4.2 Backend implementations

| Backend | `name` | Native verify | Public? | Latency | Cost per write |
|---------|--------|---------------|---------|---------|---------------|
| Hyperledger Fabric | `fabric` | FireFly REST API → chaincode query (`GetHash` / `VerifyHash`) | No (permissioned) | ~200ms | ~$0 (consortium-borne) |
| Hedera HCS | `hedera` | Mirror node REST: `GET /api/v1/topics/{id}/messages/{seq}` | Yes | ~3–5s consensus | ~$0.0001 |
| Ethereum L2 (Base/Optimism) | `ethl2` | `eth_getLogs` on event-emitting contract | Yes | ~2s confirmation | ~$0.001–0.01 |

Each backend lives under `anchors/<name>/` and exports `class XxxAnchor(AnchorBackend)`. The common interface lives in `anchors/common/interface.py`. Configuration is via `ANCHOR_BACKEND` env var.

### 4.3 Per-backend notes

**Fabric** — chaincode in Go (`anchors/fabric/chaincode/main.go`). The contract is named `LangLedgerContract` and exposes four methods, all keyed by `tenantID` so each tenant has its own independently-validated chain on-chain:

- `StoreHash(tenantID, eventID, payloadHash, prevHash) -> AuditRecord` — append-only write. Idempotent on `(tenantID, eventID)`: re-submitting with the same `payloadHash` returns the existing record; re-submitting with a different `payloadHash` is rejected as an integrity violation. Validates `prevHash` against the current per-tenant `HEAD`.
- `GetHash(tenantID, eventID) -> AuditRecord` — fetch a single anchored record. Errors if not found.
- `GetChainHead(tenantID) -> HeadState` — current per-tenant chain tip. Returns a synthetic genesis state (`payload_hash = "0"*64`, `chain_index = 0`, empty `event_id`) for tenants that haven't written yet.
- `VerifyHash(tenantID, eventID, expectedHash) -> string` — returns a JSON-encoded `{"found": bool, "match": bool, "stored_hash": string|null, "expected": string}`. Never raises on "not found" — the structured response carries that signal.

Records use the composite key `REC~<tenantID>~<eventID>`; heads use `HEAD~<tenantID>`. Receipts come from FireFly's transaction submission endpoint and include the Fabric `txId`, `blockNumber`, and the consensus timestamp from `GetTxTimestamp`. Because Fabric is permissioned, **Layer 4 Merkle anchoring is required for trust-minimization**.

**Hedera** — uses the Hedera Consensus Service. Each `write_hash` is a `TopicMessageSubmitTransaction` to a per-tenant or shared HCS topic, with payload `{event_id, payload_hash, prev_hash, ts}`. The `sequence_number` returned by HCS is the canonical anchor coordinate.

**EthL2** — a minimal Solidity contract emits `event Anchored(bytes32 indexed eventId, bytes32 payloadHash, bytes32 prevHash, string tenantId)`. Verification uses `eth_getLogs` filtered on the indexed `eventId`. The receipt includes `txHash`, `blockNumber`, and `gas_cost` denominated in wei (converted to USD off-chain).

---

## 5. Verification: 4-Layer Model

### 5.1 Verification flow

```mermaid
flowchart TD
    Start([verify event_id]) --> L1
    L1{Layer 1<br/>recompute payload_hash<br/>matches events.payload_hash?}
    L1 -->|no| FAIL1[fail: content tampered]
    L1 -->|yes| L2
    L2{Layer 2<br/>walk hash_chain<br/>chain_hash[i] = SHA256<br/>(chain_hash[i-1] \|\| payload_hash[i])?}
    L2 -->|no| FAIL2[fail: chain broken]
    L2 -->|yes| L3
    L3{Layer 3<br/>backend.verify(event_id, expected)<br/>matches?}
    L3 -->|no| FAIL3[fail: anchor mismatch]
    L3 -->|yes| MODE{Anchor backend type}
    MODE -->|hedera / ethl2| OK_PUB([is_valid = true])
    MODE -->|fabric| L4
    MODE -->|none| OK_DEV([is_valid = true,<br/>dev_mode = true])
    L4{Layer 4<br/>inclusion proof in<br/>public Merkle root?}
    L4 -->|no, but event too fresh| PENDING([is_valid = pending,<br/>pending_public_anchor = true])
    L4 -->|no, and old enough| FAIL4[fail: not in public root]
    L4 -->|yes| OK_FAB([is_valid = true])
```

### 5.2 `is_valid` matrix

| `ANCHOR_BACKEND` | Required layers | `dev_mode` | Notes |
|------------------|----------------|------------|-------|
| `none` | L1 ∧ L2 | `true` | Development only; not safe for production |
| `hedera` | L1 ∧ L2 ∧ L3 | `false` | L3 already on public chain |
| `ethl2` | L1 ∧ L2 ∧ L3 | `false` | L3 already on public chain |
| `fabric` | L1 ∧ L2 ∧ L3 ∧ L4 | `false` | L4 may lag up to `ANCHOR_INTERVAL_MINUTES`; if event age < interval, return `pending_public_anchor=true` instead of failing |

### 5.3 Response shape

```json
{
  "event_id": "...",
  "is_valid": true,
  "dev_mode": false,
  "pending_public_anchor": false,
  "layers": {
    "content": {"ok": true, "computed": "...", "stored": "..."},
    "chain":   {"ok": true, "chain_index": 1234, "prev": "...", "computed": "...", "stored": "..."},
    "anchor":  {"ok": true, "backend": "fabric", "tx_id": "...", "block_number": 482}, 
    "merkle":  {"ok": true, "root": "...", "proof": ["...", "..."], "public_tx": "..."}
  }
}
```

---

## 6. Periodic Merkle Anchoring Service

The Merkle anchoring worker (`services/anchor-batcher/`) is what makes the system **trustless under operator collusion**. It runs independently of the ingester so that ingest backpressure never blocks anchoring (and vice versa).

### 6.1 Configuration

| Env var | Default | Meaning |
|---------|---------|---------|
| `ANCHOR_INTERVAL_MINUTES` | `10` | Period between Merkle roots |
| `PUBLIC_ANCHOR_BACKEND` | `hedera` | Where to publish roots |
| `PUBLIC_HCS_TOPIC_ID` | (none) | Per-tenant or shared HCS topic |
| `MAX_BATCH_EVENTS` | `100000` | Safety cap per batch |

### 6.2 Algorithm

```
every ANCHOR_INTERVAL_MINUTES:
  for each tenant_id with unanchored events:
    1. last = SELECT MAX(last_chain_index) FROM merkle_anchors WHERE tenant_id=$1
       (or -1 if none)
    2. batch = SELECT event_id, payload_hash, chain_index
                 FROM hash_chain
                WHERE tenant_id=$1 AND chain_index > last
                ORDER BY chain_index ASC
                LIMIT MAX_BATCH_EVENTS
    3. if batch is empty: continue
    4. leaves = [SHA256(event_id || payload_hash) for each row in batch]   # already sorted by chain_index
    5. root = build_merkle_tree(leaves)
    6. receipt = await public_backend.publish_root(root, tenant_id)
    7. INSERT INTO merkle_anchors (...)
```

### 6.3 Merkle tree construction

- **Hash function**: SHA-256.
- **Leaf**: `SHA256(event_id_bytes || payload_hash_bytes)` where both are the hex strings (consistent with §3.3 string-concat convention).
- **Odd-node handling**: duplicate the last node (standard Bitcoin-style pattern).
- **Leaf ordering**: by `chain_index` ascending (deterministic given the chain).

Reference:

```python
def build_merkle(leaves: list[str]) -> tuple[str, list[list[str]]]:
    """Returns (root, levels) where levels[0]=leaves, levels[-1]=[root]."""
    if not leaves:
        raise ValueError("empty leaves")
    levels = [leaves[:]]
    cur = leaves[:]
    while len(cur) > 1:
        if len(cur) % 2 == 1:
            cur.append(cur[-1])
        nxt = [
            hashlib.sha256((cur[i] + cur[i+1]).encode()).hexdigest()
            for i in range(0, len(cur), 2)
        ]
        levels.append(nxt)
        cur = nxt
    return cur[0], levels
```

### 6.4 Merkle batching diagram

```mermaid
flowchart TB
    subgraph Tick["Every ANCHOR_INTERVAL_MINUTES"]
        SCAN[Scan unanchored events per tenant]
        SCAN --> LEAVES[Compute leaves<br/>SHA256 event_id || payload_hash]
        LEAVES --> TREE[Build Merkle tree]
        TREE --> ROOT[root_hash]
        ROOT --> PUBLISH[Publish to PUBLIC chain<br/>e.g. HCS TopicMessageSubmit]
        PUBLISH --> RECORD[INSERT merkle_anchors<br/>root_hash, seq_no, range]
    end

    subgraph TreeExample["Merkle tree (4 events)"]
        L1["leaf0<br/>SHA256(e0||h0)"]
        L2["leaf1<br/>SHA256(e1||h1)"]
        L3["leaf2<br/>SHA256(e2||h2)"]
        L4["leaf3<br/>SHA256(e3||h3)"]
        I1["intermediate0<br/>SHA256(l0||l1)"]
        I2["intermediate1<br/>SHA256(l2||l3)"]
        R["root<br/>SHA256(i0||i1)"]
        L1 --> I1
        L2 --> I1
        L3 --> I2
        L4 --> I2
        I1 --> R
        I2 --> R
    end
```

### 6.5 Inclusion proof generation (verify-time)

To prove event `e_k` is in root `R`:

```python
def inclusion_proof(levels: list[list[str]], index: int) -> list[tuple[str, str]]:
    """Returns list of (sibling_hash, 'L'|'R') from leaf up."""
    proof = []
    for level in levels[:-1]:
        sibling_idx = index ^ 1
        if sibling_idx >= len(level):
            sibling_idx = index   # duplicated last
        side = "L" if sibling_idx < index else "R"
        proof.append((level[sibling_idx], side))
        index //= 2
    return proof

def verify_inclusion(leaf: str, proof: list[tuple[str, str]], root: str) -> bool:
    cur = leaf
    for sibling, side in proof:
        cur = hashlib.sha256(
            ((sibling + cur) if side == "L" else (cur + sibling)).encode()
        ).hexdigest()
    return cur == root
```

The `tree levels` themselves do **not** need to be stored after publication — they can be recomputed from PG (the events haven't changed; that's the whole point). Only `merkle_anchors.root_hash` + the public-chain receipt are load-bearing.

### 6.6 The trust-minimization claim

Even if the operator:
- wipes PG entirely,
- compromises the Fabric consortium,
- subpoenas every operator employee,

an auditor possessing:
1. the original event content (from their own logs / a third-party copy),
2. the inclusion proof (recomputable, or archived by the auditor at audit time),
3. the public-chain Merkle root record (independently queryable from Hedera mirror nodes or an EthL2 RPC),

can verify that the event existed in the operator's ledger as of the consensus timestamp of the public root. **The operator cannot retroactively forge this.**

---

## 7. Python SDK Shape

Located at `sdk/python/langledger/`.

### 7.1 Public API

```python
from langledger import LangledgerClient, observe, LangChainCallback

client = LangledgerClient(
    url="http://localhost:8000",
    api_key="lgl_live_...",
    tenant_id="tenant_acme",
    fail_mode="open",          # 'open' | 'closed'
    timeout_s=2.0,
    max_payload_bytes=1_000_000,
)

# --- Decorator API ---
@observe(client=client, event_type="llm_call", capture_args=True, capture_return=True)
def call_llm(prompt: str) -> str:
    return openai_client.chat.completions.create(...).choices[0].message.content

# --- LangChain callback ---
from langchain_openai import ChatOpenAI
chain = ChatOpenAI(callbacks=[LangChainCallback(client=client)])

# --- Context manager (for arbitrary spans) ---
with client.span(event_type="agent_decision", input_payload={"goal": "..."}) as span:
    span.set_output({"action": "search"})
```

### 7.2 Decorator semantics

```python
@observe(client=client, event_type=EventType.LLM_CALL)
def f(x): ...
```

On call:
1. Capture `args`/`kwargs` (filtered by `capture_args`).
2. Generate `event_id` (uuid4), `span_id` (uuid4); inherit `trace_id` and `parent_span_id` from contextvars if present, otherwise start a new trace.
3. Record `start_ts` (UTC microsecond).
4. Invoke wrapped fn.
5. On return: capture result, compute `latency_ms`.
6. On exception: capture exception (type, message, traceback excerpt), `output_payload = {"error": ...}`.
7. Build `CanonicalEvent`, POST to `/v1/events`.

### 7.3 Failure semantics

| `fail_mode` | On ingester error | Use case |
|-------------|------------------|----------|
| `open` (default) | Log warning, swallow, return wrapped fn's result | Production — observability must never break the app |
| `closed` | Raise `LangledgerError` | Regulated workloads where missing audit = abort |

### 7.4 Trace propagation

The SDK uses `contextvars.ContextVar`s (`_current_trace_id`, `_current_span_id`) to propagate trace/span across nested decorated calls and through `langledger.span()` context managers. OTLP integration (when `pip install langledger[otel]`) registers a span processor that emits CanonicalEvents alongside OTel spans.

### 7.5 SDK file layout

```
sdk/python/langledger/
├── __init__.py          # public re-exports
├── client.py            # LangledgerClient (httpx)
├── decorator.py         # @observe
├── context.py           # contextvars + span() context manager
├── callbacks/
│   ├── langchain.py     # LangChainCallback
│   └── llamaindex.py    # LlamaIndexCallback (optional)
├── hash.py              # canonical_json, compute_payload_hash (mirror of server)
├── exceptions.py
└── types.py             # CanonicalEvent (Pydantic, shared shape with server)
```

The SDK ships its own copy of the canonical hash logic so it can **pre-hash client-side** and detect server-side tampering by hash mismatch — defense in depth.

---

## 8. Auditor Portal

A separate React app at `auditor-portal/`, deployed independently from the operator `dashboard/`.

### 8.1 Routes

```
/                    → landing + "paste event_id" search
/verify/:event_id    → 4-layer status view
```

### 8.2 Public verify endpoint

```
GET /public/verify/{event_id}
```

- **Authentication**: none (public).
- **Rate limit**: 60 req/min per IP, 1000/day per IP (Redis token bucket).
- **Response**: 4-layer status (see §5.3) **redacted**:
  - No `input_payload`, no `output_payload`, no `metadata`.
  - Only: `event_id`, `tenant_id` (or hash thereof, per tenant config), `event_type`, `timestamp`, `payload_hash`, `chain_hash`, anchor receipts, Merkle inclusion proof, public chain record.

### 8.3 UI panels

1. **4-layer status panel** — green/red/yellow chips for each layer with expandable details.
2. **Chain explorer** — visualize the event's position in the per-tenant hash chain (prev/next siblings, chain_index, time).
3. **Merkle proof visualization** — animated walk from leaf to root.
4. **Public chain receipt links** — deep-link to HashScan (Hedera) or BaseScan/Etherscan (EthL2).
5. **Share link** — copy URL.

### 8.4 Why a separate portal?

- **Trust separation**: the auditor portal can be served from a different domain, mirrored to IPFS, or run by a third party. The operator dashboard has authenticated read access to payloads; the auditor portal *cannot* leak payloads even if compromised.
- **DoS isolation**: rate-limited public traffic doesn't impact the operator dashboard.

---

## 9. Failure Modes

| Failure | Detection | Behavior | Recovery |
|---------|-----------|----------|----------|
| **Anchor backend down** | Anchor write timeout / error | Event still committed to PG (Layer 1+2 intact). `anchor_records.status='pending'`. Response carries `anchor_pending=true`. | Background retry worker with exponential backoff (1s, 2s, 4s, ..., capped at 5min). Manual replay CLI for permanent failures. |
| **PG down** | `psycopg` connection error | Ingester returns HTTP 503. **No events accepted.** | PG is the system of record. Application MUST handle 503 (queue events locally or shed load). |
| **Merkle anchoring service down** | Liveness probe / no recent `merkle_anchors` row | Events accumulate in `hash_chain` unanchored. Operator paged. Fabric-backed deployments degrade to `pending_public_anchor=true` for fresh events. | On recovery, the worker catches up by scanning unanchored events oldest-first; large gaps may take multiple batches. |
| **Hedera/EthL2 testnet down** | Public publish error | Fall back to alternate `PUBLIC_ANCHOR_BACKEND` if configured; otherwise queue root locally and retry. | Per-batch retry loop. Roots are idempotent (same root for the same range, so re-publish is safe). |
| **Chain fork (two concurrent appends)** | UNIQUE constraint violation on `hash_chain(tenant_id, chain_index)` | Inner transaction rolled back; ingester retries the chain-tip read. | The `SELECT ... FOR UPDATE` in §3.4 prevents this; the unique constraint is the safety net. |
| **Clock skew** | `timestamp` more than 5 min in the future or 24h in the past | Reject with 400. | Configurable bounds. |
| **Hash mismatch on read** | Layer 1 fail during verify | Return `is_valid=false`, log `tamper_detected` audit event, alert ops. | Forensic investigation; no auto-recovery (this is the alarm). |

---

## 10. Security Model

### 10.1 Authentication

- API keys: `lgl_live_<32-char-base32>`. Stored as bcrypt(key) in `api_keys` table (cost factor 12).
- Per-tenant rotation supported (multiple active keys per tenant, soft-deletable).
- Public verify endpoint: **no auth**, rate-limited only.

### 10.2 Input validation

| Field | Limit |
|-------|-------|
| Total request body | ≤ 1 MB |
| `input_payload` + `output_payload` total | ≤ 900 KB |
| `metadata` keys | ≤ 50 |
| `metadata` total size | ≤ 32 KB |
| `tenant_id` | ≤ 64 chars, `[a-zA-Z0-9_-]` |
| `event_id` | strict UUID v4 |
| `trace_id`, `span_id`, `parent_span_id` | OpenTelemetry hex string (`str`, 1–128 chars). OTel produces 32-hex-char trace IDs and 16-hex-char span IDs; we accept anything up to 128 chars so non-OTel tracers still work. **Not** UUID v4. |
| `model_name` | ≤ 128 chars |
| `timestamp` | within `[now - 24h, now + 5min]` |

### 10.3 Transport

- TLS 1.2+ required in production (HSTS on ingester).
- API key transmitted via `Authorization: Bearer ...` header only (never query string).

### 10.4 Threat model

| Threat | Defense | Residual risk |
|--------|---------|---------------|
| **Operator tampering** (DB rewrite after the fact) | Layer 4 — public Merkle root | Tampering of events *between batch boundaries* (within `ANCHOR_INTERVAL_MINUTES`). Documented. Mitigation: reduce interval, or per-event anchor for high-stakes tenants. |
| **Network MITM** | TLS + API-key bearer | TLS compromise (CA failure) |
| **Replay attacks** | `event_id` PRIMARY KEY → idempotent insert; second POST with same id returns existing row | Replay with a fresh `event_id` (which is just a new event; not a replay in the classic sense) |
| **Pre-anchor tampering window** | Documented as residual risk for Fabric mode. Hedera/EthL2 modes have ~3–15s window equal to confirmation time. | Same as above |
| **Anchor consortium collusion** (Fabric) | Layer 4 — public Merkle root | Same as operator tampering |
| **Public chain reorg** | EthL2: wait N confirmations before considering anchor final; Hedera: HCS is finality-deterministic | Very-short reorgs (<N blocks) marked `anchor_pending` |
| **Auditor portal compromise** | Read-only, redacted, no payload access | Defacement (low impact since data is provable elsewhere) |
| **Compromised SDK** | Server recomputes hash; client-side hash is advisory | Compromised SDK can omit events entirely — orthogonal problem |
| **Denial of service** | Per-tenant ingest quotas, per-IP rate limit on public endpoint | Whole-platform DDoS — out of scope, handled at edge |

### 10.5 Data retention & deletion

- Event content can be redacted (right-to-erasure) by setting `input_payload`/`output_payload` to `{"_redacted": true}` and recording a `redaction_log` row. **The `payload_hash` is NEVER recomputed** — the chain remains intact, but Layer 1 verification of redacted events will fail. The verify endpoint surfaces this as `redacted=true, was_valid_before_redaction=true` using the redaction log.
- Hashes and anchor records are never deleted — they are non-PII.

---

## 11. Open Architectural Questions

These are unresolved trade-offs that should be revisited as the system matures.

### 11.1 Off-chain Content-Addressed Storage (CAS) for payloads

**Question.** Should `input_payload` / `output_payload` be stored in CAS (e.g., S3 keyed by `SHA256(canonical_json)`) and the `events` table store only the hash?

**Pros.** Dramatically smaller PG footprint, faster index scans, easier per-region replication of hot rows.

**Cons.** Dashboard reads require two hops; CAS becomes part of the trust path (operator could withhold payload bytes); right-to-erasure becomes a CAS-level operation, not a PG operation; backfill / migration cost.

**Status.** Deferred until PG row size becomes a measured bottleneck (>5KB avg payload at >10k events/sec).

### 11.2 Multi-region anchoring

**Question.** Multi-region deployments: one global Merkle anchor, or per-region anchors?

- **Global** — single root, but cross-region PG replication latency couples the batcher to the slowest region.
- **Per-region** — independent batchers; verification UX must show "which region's root?".

**Status.** Per-region is simpler operationally; the auditor portal infers region from `tenant_id → region` mapping. Adopt per-region as default; revisit if a regulator demands a globally-ordered ledger.

### 11.3 Per-event vs batched Layer-4 anchoring

**Question.** Should every event be published to the public chain individually (lower latency to public verifiability) or batched (current design, lower cost)?

| Mode | Cost @ 100 events/min | Time to public verifiability |
|------|----------------------|-----------------------------|
| Per-event (Hedera) | ~$0.6/hr | ~5s |
| Batched 10min (Hedera) | ~$0.0006/hr | up to 10min |
| Batched 10min (EthL2) | ~$0.006/hr | up to 10min |

**Status.** Batched is the default; per-event is a **per-tenant opt-in** flag (`per_event_public_anchor=true`) for high-stakes tenants (financial, medical, legal). Implementation: the ingester directly calls the public backend on commit for those tenants; the batcher skips them.

### 11.4 Hash-chain sharding

**Question.** The per-tenant `SELECT ... FOR UPDATE` on the chain tip serializes appends. At very high ingest rates (>1k events/sec per tenant), this is a bottleneck.

**Options.**
- Sub-chains per `(tenant_id, shard_id)` where `shard_id = hash(trace_id) % N`. Verification walks each sub-chain independently; the Merkle batcher unifies them.
- Lock-free append with a background reconciliation pass.

**Status.** Not yet a problem at planned scale. Revisit if we onboard a tenant that needs >500 events/sec sustained.

### 11.5 SDK-side signing

**Question.** Should the SDK sign each event with a tenant-side keypair (Ed25519), so the operator cannot forge events on a tenant's behalf?

**Pros.** Closes a residual trust gap (operator-injected events).

**Cons.** Key management is hard; key compromise = inability to repudiate. Most LLM-audit use cases don't need this (the operator IS the customer).

**Status.** Opt-in via `client = LangledgerClient(signing_key=...)`. Signature stored in `metadata.__signature` and included in `payload_hash`.

---

## 12. Production Readiness

The following hardening is shipped (or shipping) on top of the core integrity model. These are operational concerns, not part of the cryptographic contract, but they are what makes the system safe to expose to real traffic.

- **API key auth (PG-stored).** Keys are generated as `lgl_live_<token>`, hashed (SHA-256) at rest in the `api_keys` table, and resolved per request via the `require_api_key` dependency in `services/ingester/app/auth.py`. A bootstrap key (`LANGLEDGER_API_KEY` env var) bypasses the DB lookup for first-run scenarios; production deployments should disable it once a real key is provisioned.
- **Per-key rate limiting (slowapi).** `services/ingester/app/rate_limit.py` wires `slowapi` into the FastAPI app. Limits are keyed by API-key ID when authenticated, IP address when not; quotas are configurable per route group.
- **Public auditor portal.** A standalone React app under `auditor-portal/` consumes the read-only, redacted `GET /public/verify/{event_id}` endpoint. No payloads cross the trust boundary — only hashes, chain coordinates, anchor receipts, and Merkle inclusion proofs.
- **Anchor reconciliation worker.** A scheduled scan of `anchor_records` for `status='pending'` rows that retries the anchor write with exponential backoff and surfaces permanent failures to operators (see §9). Idempotency is enforced by the backend (`StoreHash` on Fabric, indexed event-id on EthL2, mirror-node lookup on Hedera).
- **Structured error envelope.** All ingester errors return `{"error": "<machine_code>", ...}` JSON, never bare strings, so callers (SDK, dashboard, auditor portal) can branch on `error` without string-matching.
- **CI on every PR + tag-triggered SDK release.** GitHub Actions runs ingester unit tests, ingester integration tests against a real PG-16 service, SDK tests with the optional adapter dependencies installed, ruff/mypy lint, and a Fabric chaincode `go vet` + `go build`. Pushing a `sdk-v*` tag publishes the SDK to PyPI via Trusted Publishing. See `.github/workflows/ci.yml` and `release.yml`.

---

## Appendix A — Reference Verification Walk-through

Given `event_id = e3`, anchor backend `fabric`:

1. **Layer 1.** Load `events` row for `e3`. Recompute `payload_hash = SHA256(canonical_json({event_id:e3, ...}))`. Compare to `events.payload_hash`. ✓
2. **Layer 2.** Load `hash_chain` rows for `e2` and `e3`. Compute `SHA256(e2.chain_hash || e3.payload_hash)`. Compare to `e3.chain_hash`. ✓
3. **Layer 3.** Call `fabric.verify(e3, e3.chain_hash)`. Receives FireFly response with on-chain hash. ✓
4. **Layer 4.**
   - Find the `merkle_anchors` row covering `e3.chain_index` (i.e., `first_chain_index ≤ e3.chain_index ≤ last_chain_index`).
   - Rebuild the leaf array from PG for that range; compute the inclusion proof for `e3`.
   - Independently fetch the root from the public chain via `mirror_node.get_message(topic_id, sequence_number)`.
   - Verify `verify_inclusion(leaf_e3, proof, public_root)`. ✓

`is_valid = true`.

If the operator had rewritten `e3.output_payload` post-hoc:
- Layer 1 still passes if they recomputed `payload_hash`.
- Layer 2 still passes if they recomputed `chain_hash` for `e3` and every event after.
- Layer 3 fails — Fabric's on-chain hash for `e3` won't match.
- Even if they compromise the Fabric consortium, Layer 4 fails — they cannot rewrite the Hedera HCS topic message.

This is the integrity guarantee.

---

## Appendix B — Glossary

| Term | Definition |
|------|------------|
| **Canonical JSON** | Deterministic JSON serialization per §3.1 |
| **Payload hash** | SHA-256 over the canonical JSON of the 11 hash fields |
| **Chain hash** | SHA-256 over `prev_chain_hash || payload_hash`, per tenant |
| **Anchor backend** | External system (Fabric / Hedera / EthL2) recording per-event hashes |
| **Merkle anchor** | Periodic root over a range of events, published to a public chain |
| **Layer 4** | The public-chain Merkle anchor — the trust-minimization layer |
| **Genesis** | The conventional `"0" * 64` prev-hash for the first event in a tenant chain |
| **AnchorReceipt** | Per-write evidence returned by an anchor backend |
| **AnchorBackend** | Protocol all anchor adapters implement (§4.1) |
| **CanonicalEvent** | The Pydantic model that constitutes an audit event |
