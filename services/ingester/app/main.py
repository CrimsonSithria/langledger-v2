"""LangLedger v2 ingester — FastAPI entry point."""
from __future__ import annotations
import logging
import structlog
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from anchors.common.registry import get_anchor_backend

from .config import get_settings
from .routers import events, otlp, verify, ws


def _configure_logging(level: str) -> None:
    # force=True because uvicorn attaches handlers to the root logger before
    # the lifespan starts; without force this call is a no-op.
    logging.basicConfig(
        force=True,
        level=level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(getattr(logging, level.upper(), logging.INFO)),
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    _configure_logging(settings.langledger_log_level)
    log = structlog.get_logger("langledger.startup")
    log.info("ingester.start", env=settings.langledger_env, anchor_backend=settings.anchor_backend)
    # Build the anchor backend once at startup and expose via app.state.
    # Routers/services read it via app.state.anchor or via Depends.
    anchor = get_anchor_backend(settings.anchor_backend)
    app.state.anchor = anchor
    log.info("anchor.ready", backend=anchor.name)
    try:
        yield
    finally:
        log.info("ingester.stop")
        aclose = getattr(anchor, "aclose", None)
        if aclose is not None:
            try:
                await aclose()
            except Exception:
                log.warning("anchor.close_failed", backend=anchor.name)


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="LangLedger v2",
        version="2.0.0a0",
        description="Tamper-evident audit logs for LLM applications",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(events.router)
    app.include_router(verify.router)
    app.include_router(otlp.router)
    app.include_router(ws.router)

    @app.get("/health", tags=["health"])
    async def health() -> dict:
        return {"status": "ok", "version": "2.0.0a0", "anchor_backend": settings.anchor_backend}

    return app


app = create_app()
