# Security policy

## Reporting

Found a security issue? Please report it via a
[GitHub private security advisory](https://github.com/CrimsonSithria/langledger-v2/security/advisories/new).
Please DO NOT open a public issue for anything involving:
- Authentication bypass
- Hash chain forgery
- Tenant isolation bypass
- Anchor backend integrity violations

## Threat model

LangLedger v2's threat model:

| Threat | Mitigation |
|---|---|
| Operator tampering with stored events | Anchor backend (Fabric / Hedera / EthL2) — independent verification path. Periodic Merkle anchor to public chain (Phase 6) for defense against the operator themselves. |
| Network MITM | TLS required in production. CORS allowlist enforced. |
| Replay attacks | event_id idempotency + UNIQUE (trace_id, span_id). |
| Brute-force on API keys | Per-key rate limiting (slowapi). Keys hashed (SHA-256) in PG; raw key returned once. |
| Cross-tenant access | api_key.tenant_id overrides request body's tenant_id. |
| SQL injection | SQLAlchemy parameterized queries throughout. |
| Resource exhaustion | INGESTER_MAX_PAYLOAD_MB, batch size cap (1000), rate limits. |
| Public verify abuse / scraping | 60 req/hour/IP via slowapi. Payloads NEVER in the response — only hashes + proof. |
| Pre-anchor tampering | Residual risk: events between PG-write and anchor-write can be tampered without detection until anchor is queried. Mitigation: small window (typically <1s), Layer 4 Merkle anchor (Phase 6) closes the window further. |

## What we don't claim

- We do not protect against compromise of the SDK key material on the user's
  side. If the API key is leaked, the leaker can write events on your behalf.
  Rotate keys regularly.
- We do not encrypt event payloads at rest beyond PG's column encryption
  features (if enabled). Payloads are visible to anyone with PG read access.
  For payload-level privacy, use content-addressed storage (Phase 7+).
