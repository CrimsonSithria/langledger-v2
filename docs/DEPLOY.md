# LangLedger v2 — Production Deploy Guide

This guide covers a production-grade deployment of LangLedger v2 on Kubernetes
using the Helm chart at `infra/helm/langledger/`. The local
`infra/docker/docker-compose.yml` file is for development only and is not
discussed here.

---

## 1. Architecture in production

```
                            ┌─────────────────────────────┐
   Internet (TLS)           │      Ingress Controller     │
   ──────────────────▶─────▶│       (nginx-ingress)       │
                            └──────────────┬──────────────┘
                                           │
                  ┌────────────────────────┼────────────────────────┐
                  │                        │                        │
                  ▼                        ▼                        ▼
        api.langledger.example.com   verify.langledger.example.com
                  │                                │
                  ▼                                ▼
         ┌─────────────────┐              ┌──────────────────┐
         │ ingester (FastAPI)│            │  auditor-portal  │
         │  HPA-scaled,    │              │  (static nginx)  │
         │  stateless      │              └────────┬─────────┘
         └────────┬────────┘                       │ CORS-locked
                  │                                │ XHR to /v1/public/verify/*
                  │              ┌─────────────────┘
                  │              ▼
                  │     (same ingester service, public-verify path)
                  │
                  │ async writes
                  ▼
   ┌──────────────────────────────────────┐
   │  Managed Postgres 16 (RDS/Cloud SQL) │  ← system of record
   └──────────────────────────────────────┘
                  │
                  │ event hash + Merkle root
                  ▼
   ┌──────────────────────────────────────┐
   │  Anchor backend (configurable)       │
   │   ─ fabric: FireFly + chaincode      │  ← Layer 3 integrity
   │   ─ hedera: HCS topic via SDK         │
   │   ─ ethl2:  ProofRegistry contract    │
   └──────────────────────────────────────┘
                  │
                  │ (Phase 6) periodic batch
                  ▼
   ┌──────────────────────────────────────┐
   │  Public-chain Merkle anchor          │  ← Layer 4 (notarial)
   │   (Hedera mainnet topic by default)  │
   └──────────────────────────────────────┘
```

### Components

| Component        | Type                  | Replicas | State    |
|------------------|-----------------------|----------|----------|
| ingester         | FastAPI Deployment    | 2+ (HPA) | Stateless |
| auditor-portal   | Static nginx Deployment | 2+     | Stateless |
| Postgres         | Managed external      | 1 + RR   | Stateful (SoR) |
| Fabric / Hedera  | External / SDK client | n/a      | External |

### Network posture

- TLS is terminated at the ingress controller (cert-manager + Let's Encrypt).
- `api.langledger.example.com`: ingester. Most routes require a valid API key.
- `verify.langledger.example.com`: auditor portal. The portal makes
  cross-origin XHR calls back to the ingester's `/v1/public/verify/*` routes.
  CORS on the ingester is locked to the portal's origin via
  `INGESTER_CORS_ORIGINS`.
- East-west traffic between portal and ingester is cluster-internal over the
  `ClusterIP` service when both run in the same cluster — the public DNS is
  for the auditor's browser.

---

## 2. Prerequisites

- Kubernetes 1.27+ cluster (EKS / GKE / AKS / on-prem)
- Helm 3.13+
- `kubectl` configured against the target cluster
- A managed Postgres 16 instance (RDS / Cloud SQL / Azure DB), reachable from
  the cluster. SSL strongly recommended.
- An ingress controller installed in the cluster (this guide assumes
  ingress-nginx; adapt the annotations for Traefik / GCE / ALB)
- cert-manager installed with a working ClusterIssuer (`letsencrypt-prod`) if
  you want automatic TLS
- Optional: managed Redis (ElastiCache / Memorystore) for distributed
  rate-limit storage — without it, slowapi rate counters are per-pod and
  scale poorly past 2 replicas
- For Fabric anchoring: a running [FireFly](https://hyperledger.github.io/firefly/)
  instance with the LangLedger chaincode (`chaincode/langledger-cc`) deployed
  to the configured channel
- For Hedera anchoring: a Hedera operator account funded with HBAR and a
  topic ID created via the SDK (or the chain explorer)
- For ETH L2 anchoring: an RPC endpoint, a funded wallet, and the
  `ProofRegistry` contract address (see `anchors/ethl2/`)

### Sanity check before installing

```bash
helm version
kubectl get nodes
kubectl get ingressclass
kubectl get clusterissuer letsencrypt-prod
```

---

## 3. Create the Secret

Secrets are NEVER committed to git or values files. Create them out-of-band:

```bash
kubectl create namespace langledger

kubectl create secret generic langledger-secrets \
  -n langledger \
  --from-literal=DATABASE_URL='postgresql+asyncpg://langledger:STRONG_PW@pg.example.internal:5432/langledger?ssl=require' \
  --from-literal=LANGLEDGER_API_KEY='unused-in-prod-but-present' \
  --from-literal=LANGLEDGER_ADMIN_SECRET="$(openssl rand -hex 32)"
```

Add anchor-backend credentials only if you intend to enable them now:

```bash
# Hedera (if anchor=hedera)
kubectl create secret generic langledger-secrets \
  -n langledger \
  --from-literal=DATABASE_URL='...' \
  --from-literal=LANGLEDGER_API_KEY='...' \
  --from-literal=LANGLEDGER_ADMIN_SECRET='...' \
  --from-literal=HEDERA_OPERATOR_ID='0.0.123456' \
  --from-literal=HEDERA_OPERATOR_KEY='302e020100300506032b657004220420...' \
  --dry-run=client -o yaml | kubectl apply -f -

# Fabric (if anchor=fabric)
#   --from-literal=FABRIC_FIREFLY_URL='https://firefly.internal:5000'

# ETH L2 (if anchor=ethl2)
#   --from-literal=ETHL2_PRIVATE_KEY='0x...'
```

Required keys (chart will inject all of them via `envFrom: secretRef`):

| Key                       | When required                  |
|---------------------------|--------------------------------|
| `DATABASE_URL`            | Always                         |
| `LANGLEDGER_API_KEY`      | Always (legacy dev fallback)   |
| `LANGLEDGER_ADMIN_SECRET` | Always (for `/v1/admin/*`)     |
| `FABRIC_FIREFLY_URL`      | `ANCHOR_BACKEND=fabric`        |
| `HEDERA_OPERATOR_ID`      | `ANCHOR_BACKEND=hedera`        |
| `HEDERA_OPERATOR_KEY`     | `ANCHOR_BACKEND=hedera`        |
| `ETHL2_PRIVATE_KEY`       | `ANCHOR_BACKEND=ethl2`         |

Rotate `LANGLEDGER_ADMIN_SECRET` periodically — it controls API-key
provisioning. Use a sealed-secrets / external-secrets operator for production
to keep these out of `kubectl` shell history and `etcd` plaintext.

---

## 4. Install the chart

Create a `prod-values.yaml` overlay (do **not** commit secrets here):

```yaml
ingester:
  image:
    tag: "2.0.0-alpha.5"   # pinned, never use :latest
  replicaCount: 3

auditorPortal:
  image:
    tag: "2.0.0-alpha.5"

ingress:
  enabled: true
  hosts:
    - host: api.langledger.acme.com
      service: ingester
    - host: verify.langledger.acme.com
      service: auditor-portal
  tls:
    - secretName: langledger-tls
      hosts:
        - api.langledger.acme.com
        - verify.langledger.acme.com

config:
  INGESTER_CORS_ORIGINS: "https://verify.langledger.acme.com"
  ANCHOR_BACKEND: "none"          # flip to hedera once creds are ready

autoscaling:
  enabled: true
  minReplicas: 3
  maxReplicas: 12
```

Install:

```bash
helm lint ./infra/helm/langledger
helm install langledger ./infra/helm/langledger \
  -n langledger \
  --create-namespace \
  -f prod-values.yaml \
  --wait --timeout 5m
```

Verify:

```bash
kubectl -n langledger get pods,svc,ingress
kubectl -n langledger logs deploy/langledger-ingester --tail=50
```

---

## 5. Migrations

Migrations are handled by a `pre-install,pre-upgrade` Helm hook (`Job`) that
runs `alembic upgrade head` using the ingester image against
`DATABASE_URL`. The hook blocks the install/upgrade until migrations
succeed; ingester pods come up only after the schema is current.

**Roll-forward only.** Alembic downgrade paths exist but are not part of the
supported deploy flow — if a migration fails, fix forward.

To inspect:

```bash
kubectl -n langledger get jobs
kubectl -n langledger logs job/langledger-migrate
```

Manual run (e.g. after a manual revert):

```bash
kubectl -n langledger run alembic --rm -it --restart=Never \
  --image=ghcr.io/crimsonsithria/langledger-ingester:2.0.0-alpha.5 \
  --env-from-secret=langledger-secrets \
  -- alembic upgrade head
```

---

## 6. Smoke-test the deployment

```bash
URL="https://api.langledger.acme.com"

# 6.1 health
curl -fsS "$URL/health"

# 6.2 create the first API key (admin path)
ADMIN_SECRET="$(kubectl -n langledger get secret langledger-secrets \
  -o jsonpath='{.data.LANGLEDGER_ADMIN_SECRET}' | base64 -d)"

API_KEY=$(curl -fsS -X POST "$URL/v1/admin/api-keys" \
  -H "x-admin-secret: $ADMIN_SECRET" \
  -H "content-type: application/json" \
  -d '{"tenant_id": "smoke-test", "name": "primary"}' \
  | jq -r .raw_key)

echo "API key (store this!): $API_KEY"

# 6.3 POST an event
EVENT_ID=$(curl -fsS -X POST "$URL/v1/events" \
  -H "authorization: Bearer $API_KEY" \
  -H "content-type: application/json" \
  -d '{
    "trace_id": "smoke-trace-1",
    "span_id": "smoke-span-1",
    "model": "gpt-4o-mini",
    "input": "ping",
    "output": "pong",
    "metadata": {"env": "smoke-test"}
  }' | jq -r .event_id)

echo "wrote event $EVENT_ID"

# 6.4 verify it
curl -fsS "$URL/v1/verify/$EVENT_ID" | jq .
```

A successful verify response shows `status: "verified"` and (with
`ANCHOR_BACKEND=none`) Layer 1 + Layer 2 passing. Layer 3 reports
`skipped: true` until an anchor backend is configured.

---

## 7. Generate the first API key

(Same call as 6.2; broken out here for visibility.)

```bash
curl -X POST $URL/v1/admin/api-keys \
  -H "x-admin-secret: $LANGLEDGER_ADMIN_SECRET" \
  -H "content-type: application/json" \
  -d '{"tenant_id": "my-team", "name": "primary"}'
```

The response includes `raw_key` exactly once — there is no recovery path. PG
stores only the SHA-256 of the key. If you lose it, revoke and reissue.

To list keys for a tenant:

```bash
curl $URL/v1/admin/api-keys?tenant_id=my-team -H "x-admin-secret: $ADMIN_SECRET"
```

To revoke:

```bash
curl -X POST $URL/v1/admin/api-keys/$KEY_ID/revoke \
  -H "x-admin-secret: $ADMIN_SECRET"
```

---

## 8. Enable Hedera anchoring

1. Create a Hedera operator account on mainnet and fund it (~10 HBAR is
   enough for tens of thousands of HCS messages).
2. Create an HCS topic:
   ```bash
   node anchors/hedera/scripts/create-topic.js   # writes topic-id.json
   ```
3. Patch the Secret to include the operator creds:
   ```bash
   kubectl -n langledger patch secret langledger-secrets --type=merge -p '{
     "stringData": {
       "HEDERA_OPERATOR_ID": "0.0.123456",
       "HEDERA_OPERATOR_KEY": "302e0201..."
     }
   }'
   ```
4. Update `prod-values.yaml`:
   ```yaml
   config:
     ANCHOR_BACKEND: hedera
     HEDERA_NETWORK: mainnet
     HEDERA_TOPIC_ID: "0.0.7654321"
   ```
5. `helm upgrade langledger ./infra/helm/langledger -n langledger -f prod-values.yaml`
6. POST a new event and verify Layer 3 returns `valid: true` with a non-null
   `consensus_timestamp`.

---

## 9. Enable Fabric anchoring

1. Deploy the LangLedger chaincode (`chaincode/langledger-cc`) to your Fabric
   channel via FireFly.
2. Patch the Secret with `FABRIC_FIREFLY_URL`.
3. Update `prod-values.yaml`:
   ```yaml
   config:
     ANCHOR_BACKEND: fabric
     FABRIC_FIREFLY_NAMESPACE: default
     FABRIC_CHANNEL: langledger-channel
     FABRIC_CHAINCODE: langledger-cc
   ```
4. `helm upgrade ...`
5. POST a new event and verify Layer 3 shows a Fabric tx ID + block number.

---

## 10. Operate

### Logs

- Application logs are structured JSON via `structlog` to stdout.
- Use Fluent Bit / Vector / promtail to ship to your log store of choice
  (Loki, CloudWatch, Datadog).
- Key correlators: `request_id`, `tenant_id`, `event_id`, `trace_id`.

### Metrics (planned — Phase 7+)

- A Prometheus exporter on `/metrics` will be added in a future release.
- Until then, scrape RED metrics from your ingress controller and resource
  metrics from kube-state-metrics.

### Alerts (recommended)

| Alert                                        | Severity |
|----------------------------------------------|----------|
| `/health` failing on >50% of ingester pods   | page     |
| Anchor backend `anchor_pending` count > 1000 | page     |
| Anchor writes with `status='failed'` > 0     | page     |
| Migration job failed                         | page     |
| HPA pegged at maxReplicas for >15 min        | ticket   |
| Postgres CPU > 80% for 10 min                | ticket   |

### Routine ops

- Rotate `LANGLEDGER_ADMIN_SECRET` quarterly.
- Audit API keys monthly (list + cross-check with tenant owners).
- Apply PG patches during the documented maintenance window.

---

## 11. Backup + DR

Postgres is the **system of record**. The anchor backend is the
**integrity tier** — it answers "was this event tampered with?" but does not
let you reconstruct event payloads.

### Backup strategy

- PG snapshots: **4× daily**, **30-day retention** (RDS automated backups
  with a copy to a separate region).
- PITR (point-in-time recovery): enable WAL archiving to S3 / GCS, retain 7
  days.
- Encrypted secrets manifests (Sealed Secrets / External Secrets) are
  reproducible from source-of-truth (Vault / KMS). Do not back up plaintext
  `Secret` resources.

### DR scenarios

| Scenario                            | RTO   | Recovery path |
|-------------------------------------|-------|----------------|
| Cluster lost                        | 1 h   | Restore PG snapshot, `helm install` against new cluster |
| PG primary lost                     | 15 m  | Failover to read-replica, promote, update `DATABASE_URL` |
| PG fully wiped, no backup           | n/a   | Data loss for unsanchored events. Anchored events: auditor can verify any external copy of event data using anchor receipt — but cannot enumerate. |
| Anchor backend lost                 | 0     | Ingester continues; backfill on recovery |

### Auditor disaster guarantee

If PG is wiped *and* a third party (the customer) has retained their own
copy of the event payload + the anchor receipt, the auditor can still verify
that the customer's copy is authentic. This is the entire point of an
anchor backend — even total operator failure cannot destroy verifiability.

---

## 12. Scaling

### Ingester

- **Stateless.** Horizontal scaling is the right answer. Use the HPA
  (enabled in `prod-values.yaml`).
- **Per-pod SDK clients.** Fabric / Hedera / EthL2 clients are
  re-instantiated per pod. There is no shared connection pool — this is
  intentional (avoids a shared-state failure mode) but it means cold-start
  latency includes anchor-client init.
- **Connection pool sizing.** Set
  `SQLALCHEMY_POOL_SIZE` × `replicas` < PG `max_connections - 20%`. With
  default pool size 10 and `max_connections=100`, cap replicas at ~7. Tune
  PG up before you tune replicas up.

### Rate limiting — the multi-pod gotcha

`slowapi` defaults to in-memory storage. With >1 ingester pod, each pod
has its own counter — effective rate limit becomes `limit × replica_count`.

Fix: provision a managed Redis and set
`INGESTER_RATE_LIMIT_STORAGE_URI=redis://...` (planned config knob).
For now, with `replicaCount: 2` and `INGESTER_RATE_LIMIT_PER_MINUTE: 600`,
real per-key limit is effectively 1200/min. Adjust expectations or wire up
Redis.

### Auditor portal

- Static assets — scale freely. Or front it with a CDN and drop the in-cluster
  copy entirely.

---

## 13. Upgrading

```bash
helm upgrade langledger ./infra/helm/langledger \
  -n langledger \
  -f prod-values.yaml \
  --wait --timeout 5m
```

Order of operations during an upgrade:

1. Helm renders new manifests.
2. The `pre-upgrade` migration hook job runs `alembic upgrade head`.
3. If the migration job fails, the upgrade aborts — old pods remain serving.
4. On success, the ingester Deployment rolls (RollingUpdate, `maxUnavailable: 0`).
5. The auditor portal rolls.

Alembic migrations are **forward-only** in production. We do not test
`alembic downgrade` in CI. If you need to roll back schema, restore from PG
snapshot — do not run a downgrade against live data.

To roll back **just the app** (compatible schema):

```bash
helm rollback langledger 1 -n langledger
```

---

## 14. Threat model in production

What does production LangLedger actually defend against?

| Attack                                              | Defense                                                                 |
|-----------------------------------------------------|-------------------------------------------------------------------------|
| External attacker tampers with PG rows              | Hash chain (Layer 1) — recompute fails. With anchor enabled, also Layer 3. |
| External attacker replays a stolen event            | `event_id` idempotency + `UNIQUE(trace_id, span_id)`                    |
| External attacker forges a write (no API key)       | Bearer auth required, key hashed in PG                                  |
| External attacker steals an API key                 | Tenant scoping limits blast radius. Revocation via `/v1/admin/api-keys/.../revoke`. Rotate. |
| DoS via large payloads                              | `INGESTER_MAX_PAYLOAD_MB` (default 1 MB), batch cap 1000                |
| DoS via request flooding                            | Per-key slowapi rate limit, ingress controller-level limits             |
| Auditor portal scraping                             | `/v1/public/verify/*` returns hashes + proof only, never payloads. 60 req/hour/IP. |
| **Internal operator tampering with PG**             | Defeated ONLY by anchor backend. With `ANCHOR_BACKEND=none`, an internal operator can rewrite history undetected. |
| Pre-anchor tampering (the gap)                      | Window between PG write and anchor write is ~milliseconds to seconds. Phase 6 Merkle anchoring closes this further with periodic batched anchors to a public chain. |
| Postgres credential leak                            | Limit PG user privileges (no `DROP TABLE`, no DDL except via migration role) |
| SQL injection                                       | SQLAlchemy parameterized queries; no string concat anywhere             |
| Cross-tenant data access                            | `api_key.tenant_id` overrides body — request-body `tenant_id` is ignored |

**What we explicitly do NOT defend against:**

- Compromise of the customer's SDK key material. If their API key leaks,
  the leaker can write events on their behalf. Rotate keys regularly.
- Payload-level confidentiality. Event payloads are stored in plaintext in
  PG (column-level encryption is on the customer's side via PG features if
  needed). Phase 7+ adds content-addressed storage for payload privacy.
- Coercion of the anchor backend operator. If your Hedera operator key is
  seized, an attacker can write false anchors. Use HSMs for the operator
  key in regulated environments.

---

## Appendix A — Quickref commands

```bash
# Lint chart
helm lint infra/helm/langledger

# Dry-run render
helm template langledger infra/helm/langledger -f prod-values.yaml

# Install
helm install langledger infra/helm/langledger -n langledger \
  --create-namespace -f prod-values.yaml --wait

# Upgrade
helm upgrade langledger infra/helm/langledger -n langledger \
  -f prod-values.yaml --wait

# Inspect rendered manifests after install
helm get manifest langledger -n langledger

# Tail ingester logs
kubectl -n langledger logs -l app.kubernetes.io/component=ingester \
  -f --tail=200 --max-log-requests=10

# Run a one-off migrate
kubectl -n langledger create job manual-migrate \
  --from=job/langledger-migrate
```

## Appendix B — Values reference

The chart's `values.yaml` is the canonical reference. Key knobs:

| Path                                       | Default                              | Notes |
|--------------------------------------------|--------------------------------------|-------|
| `ingester.image.tag`                       | `""` (falls back to `appVersion`)    | Pin in prod |
| `ingester.replicaCount`                    | `2`                                  | Lower bound; HPA can scale |
| `auditorPortal.enabled`                    | `true`                               | Disable if hosted on a CDN |
| `ingress.enabled`                          | `false`                              | Set `true` in prod |
| `secrets.existingSecret`                   | `langledger-secrets`                 | Must exist before install |
| `config.ANCHOR_BACKEND`                    | `none`                               | `none | fabric | hedera | ethl2` |
| `config.INGESTER_CORS_ORIGINS`             | demo origin                          | Lock to your portal host |
| `autoscaling.enabled`                      | `false`                              | Turn on in prod |

## Appendix C — Known limitations

- No Prometheus `/metrics` endpoint yet (Phase 7+).
- `slowapi` rate limiting is per-pod without Redis.
- No `postgresql` subchart shipped — bring your own managed PG.
- No NetworkPolicy templates yet; add cluster-wide policies if your platform
  requires it.
- No PodDisruptionBudget templates yet; add one for the ingester if you run
  >2 replicas in a single AZ.
