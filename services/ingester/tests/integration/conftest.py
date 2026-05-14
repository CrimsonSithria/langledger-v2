import os
import sys
from pathlib import Path

import pytest
import pytest_asyncio
import sqlalchemy
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

# Ensure repo root is on sys.path so `services.ingester.app...` imports resolve.
sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from anchors.common.null import NullAnchor  # noqa: E402
from services.ingester.app.config import get_settings  # noqa: E402
from services.ingester.app.db import get_session  # noqa: E402
from services.ingester.app.db import schema  # noqa: E402, F401 — registers tables on Base.metadata
from services.ingester.app.db.base import Base  # noqa: E402
from services.ingester.app.main import create_app  # noqa: E402


TEST_DATABASE_URL = os.getenv(
    "TEST_DATABASE_URL",
    "postgresql+asyncpg://langledger:langledger@localhost:5433/langledger_test",
)


@pytest_asyncio.fixture
async def engine():
    """Function-scoped engine: each test gets a fresh asyncpg pool bound to
    its own event loop. Session-scoping the engine causes asyncpg to attach
    futures to the session loop while tests run on per-function loops, which
    raises "got Future attached to a different loop"."""
    eng = create_async_engine(TEST_DATABASE_URL, echo=False)
    try:
        async with eng.connect() as conn:
            await conn.execute(sqlalchemy.text("SELECT 1"))
    except Exception as e:
        await eng.dispose()
        pytest.skip(f"test database not reachable at {TEST_DATABASE_URL}: {e}")
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    yield eng
    await eng.dispose()


@pytest_asyncio.fixture
async def db_session(engine):
    SessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with SessionLocal() as session:
        try:
            yield session
        finally:
            await session.rollback()


@pytest_asyncio.fixture
async def app(db_session):
    application = create_app()

    async def _override_get_session():
        yield db_session

    application.dependency_overrides[get_session] = _override_get_session
    # The lifespan normally builds app.state.anchor; in tests we skip lifespan
    # (ASGITransport doesn't run it by default) so set it manually.
    application.state.anchor = NullAnchor()
    # Reset rate-limit state between tests so test order doesn't matter.
    if hasattr(application.state, "limiter"):
        application.state.limiter.reset()
    return application


@pytest_asyncio.fixture
async def client(app):
    """AsyncClient with the legacy dev API key pre-injected.

    All ingest endpoints require x-langledger-api-key. In development env
    (the default in tests), the dev-bypass branch of `require_api_key`
    accepts settings.langledger_api_key without a DB lookup and returns
    a context with `is_dev_bypass=True`. Routers skip the tenant_id
    override for dev-bypass so existing tests' per-tenant assertions hold.
    """
    settings = get_settings()
    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
        headers={"x-langledger-api-key": settings.langledger_api_key},
    ) as ac:
        yield ac
