# LangLedger v2 — Fabric Chaincode

Append-only, per-tenant audit ledger for LangLedger v2. This chaincode is the
source-of-truth for Layer 3 verification: the ingester computes a SHA-256 of
each event's canonical payload and anchors it here. Auditors and verifiers can
later query the chaincode to confirm an event's payload hash hasn't been
tampered with.

## Design

- **Per-tenant chains**: each `tenant_id` owns an independent hash chain. A
  tenant's first record points to `GenesisHash` (`"0" * 64`); subsequent
  records' `prev_hash` must equal the prior record's `payload_hash`.
- **Append-only**: `StoreHash` rejects any submission whose `prev_hash`
  doesn't match the current head — protecting against forks, replays, or
  out-of-order anchoring.
- **Idempotent**: re-submitting the same `(tenant_id, event_id, payload_hash)`
  triple returns the existing record. Re-submitting the same
  `(tenant_id, event_id)` with a *different* hash is an integrity violation.
- **Storage layout**:
  - `REC~<tenant>~<event_id>` → `AuditRecord` JSON
  - `HEAD~<tenant>` → `HeadState` JSON

## API surface

| Method          | Type     | Purpose                                                |
| --------------- | -------- | ------------------------------------------------------ |
| `InitLedger`    | Submit   | No-op. Heads are created lazily on first `StoreHash`.  |
| `StoreHash`     | Submit   | Anchor a hash; validates chain link & idempotency.     |
| `GetHash`       | Evaluate | Return the stored `AuditRecord` for `(tenant, event)`. |
| `GetChainHead`  | Evaluate | Return the current tip `HeadState` for a tenant.       |
| `VerifyHash`    | Evaluate | Check whether stored hash matches an expected value.   |

## Build

```bash
go mod tidy
go build ./...
```

## Test

```bash
go test ./...
```

Uses `fabric-chaincode-go/shimtest.MockStub` injected into a real
`contractapi.TransactionContext` — no Fabric peer required.

## Deploy

Handled by FireFly. See `scripts/deploy_fabric.sh` (Phase 2 Wave 2, TODO).
