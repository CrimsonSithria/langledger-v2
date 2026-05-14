# Contributing to LangLedger v2

Thanks for working on LangLedger. This doc covers the local dev loop, the test tiers, how to extend the anchor backends, and how we review code.

## Setup

Requires `uv` (>=0.5), Python 3.12, Go 1.21+, Docker (for the integration PG).

```bash
git clone https://github.com/CrimsonSithria/langledger-v2.git
cd langledger-v2
uv sync --extra dev
```

For the SDK extras (LangChain / OpenAI / Claude Agent SDK adapters):

```bash
uv pip install langchain-core openai claude-agent-sdk respx
```

## Running tests

There are three Python test tiers plus the Go chaincode. Match what CI runs in `.github/workflows/ci.yml`.

### 1. Ingester unit tests (no external deps)

```bash
uv run pytest services/ingester/tests/unit -q
```

### 2. Ingester integration tests (real Postgres)

Spin up a disposable PG on port 5436:

```bash
docker run --rm -d \
  --name langledger-test-pg \
  -e POSTGRES_USER=langledger \
  -e POSTGRES_PASSWORD=langledger \
  -e POSTGRES_DB=langledger_test \
  -p 5436:5432 \
  postgres:16-alpine

export TEST_DATABASE_URL=postgresql+asyncpg://langledger:langledger@localhost:5436/langledger_test
uv run pytest services/ingester/tests/integration -q

docker stop langledger-test-pg
```

### 3. SDK tests

```bash
PYTHONPATH=sdk/python:. uv run pytest sdk/python/tests -q
```

### 4. Fabric chaincode

```bash
cd anchors/fabric/chaincode
go mod tidy
go vet ./...
go build ./...
go test ./...
```

### Lint / typecheck

```bash
uv run ruff check services/ingester/app sdk/python/langledger
uv run mypy services/ingester/app   # currently warn-only in CI
```

## Adding a new anchor backend

Backends live under `anchors/<name>/` and satisfy the `AnchorBackend` protocol in `anchors/common/interface.py`.

1. **Create the package.** `anchors/<name>/__init__.py`, `anchors/<name>/adapter.py`.
2. **Implement the protocol.** Subclass / duck-type `AnchorBackend`. Required methods:
   - `write_hash(event_id, payload_hash, prev_hash, tenant_id) -> AnchorReceipt`
   - `get_hash(event_id, tenant_id) -> AnchorRecord | None`
   - `get_head(tenant_id) -> AnchorHead`
   - `verify(event_id, expected_hash, tenant_id) -> AnchorVerification`
   - `healthcheck() -> bool`
   `write_hash` MUST be idempotent on `(event_id, tenant_id)`.
3. **Register it.** Add the backend to the dispatch table in `anchors/common/registry.py`. The selector is the `ANCHOR_BACKEND` env var.
4. **Add unit tests** under `services/ingester/tests/unit/test_<name>_adapter.py`. Mock the network layer; test idempotency, the integrity-error path, and the not-found path on `get_hash`.
5. **Document it** in `docs/ARCHITECTURE.md` §4.2 (the backend table) and §4.3 (per-backend notes).

## Commit messages

We use [Conventional Commits](https://www.conventionalcommits.org/):

```
feat: add Hedera HCS anchor backend
fix(ingester): tenant lock release on chain insert failure
docs: clarify Layer 4 batching window
test(sdk): cover decorator + LangChain callback interop
chore(ci): bump setup-uv to v3
```

Types in active use: `feat`, `fix`, `docs`, `test`, `refactor`, `chore`, `ci`. Scope is optional but encouraged.

Do not amend pushed commits on `main`. For local cleanup before pushing a PR branch, rebase is fine.

## Code review loop

Every PR is reviewed by Codex / reviewer agents that flag:
- Missing tests for new branches
- Hash-input field drift between SDK and server
- Type-annotation regressions
- Stale ARCHITECTURE.md claims (the doc is canonical — keep it in sync)

Address all flagged items before requesting human review. If a reviewer note is wrong, push back with the specific reason — don't silently dismiss.

## Releasing the SDK

The SDK ships from `sdk/python/`. Cutting a release:

1. Bump `version` in `sdk/python/pyproject.toml`.
2. Tag the commit: `git tag sdk-v2.0.0a1 && git push --tags`.
3. The `release.yml` workflow builds and publishes to PyPI via Trusted Publishing.

The ingester service is deployed separately (not via PyPI).
