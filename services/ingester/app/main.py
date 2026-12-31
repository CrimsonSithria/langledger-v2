"""LangLedger v2 ingester — FastAPI entry point."""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from anchors.common.registry import get_anchor_backend

from .config import get_settings
from .db import SessionLocal
from .errors import register_error_handlers
from .rate_limit import SlowAPIMiddleware, limiter
from .routers import admin, events, otlp, public, verify, ws
from .services.anchor_reconciler import AnchorReconciler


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
        wrapper_class=structlog.make_filtering_bound_logger(
            getattr(logging, level.upper(), logging.INFO)
        ),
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
    reconciler = AnchorReconciler(SessionLocal, anchor, poll_interval_seconds=30.0)
    reconciler.start()
    app.state.reconciler = reconciler
    try:
        yield
    finally:
        log.info("ingester.stop")
        try:
            await reconciler.stop()
        except Exception:
            log.warning("anchor.reconciler.stop_failed")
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

    # Rate limiting (slowapi). limiter is shared across routers via app.state.
    app.state.limiter = limiter
    app.add_middleware(SlowAPIMiddleware)

    # Consistent error envelope for HTTP, validation, and rate-limit errors.
    register_error_handlers(app)

    app.include_router(events.router)
    app.include_router(verify.router)
    app.include_router(otlp.router)
    app.include_router(ws.router)
    app.include_router(public.router)
    app.include_router(admin.router)

    @app.get("/health", tags=["health"])
    async def health() -> dict:
        return {"status": "ok", "version": "2.0.0a0", "anchor_backend": settings.anchor_backend}

    return app


app = create_app()
