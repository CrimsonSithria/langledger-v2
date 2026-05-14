"""Structured error envelope used by all router exception handlers."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException


class ErrorEnvelope(BaseModel):
    """Consistent error shape across all endpoints."""

    error_code: str  # machine-readable: "invalid_api_key" | "rate_limited" | "duplicate_event" | ...
    message: str  # human-readable summary
    detail: dict[str, Any] = Field(default_factory=dict)
    request_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


def _code_for_status(s: int) -> str:
    return {
        400: "bad_request",
        401: "unauthorized",
        403: "forbidden",
        404: "not_found",
        409: "duplicate",
        413: "payload_too_large",
        422: "validation_error",
        429: "rate_limited",
        500: "internal_error",
        503: "service_unavailable",
    }.get(s, "error")


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(StarletteHTTPException)
    async def http_exc(request: Request, exc: StarletteHTTPException):
        return JSONResponse(
            status_code=exc.status_code,
            content=ErrorEnvelope(
                error_code=_code_for_status(exc.status_code),
                message=str(exc.detail),
            ).model_dump(mode="json"),
        )

    @app.exception_handler(RequestValidationError)
    async def validation_exc(request: Request, exc: RequestValidationError):
        return JSONResponse(
            status_code=422,
            content=ErrorEnvelope(
                error_code="validation_error",
                message="request validation failed",
                detail={"errors": exc.errors()},
            ).model_dump(mode="json"),
        )

    # Rate limit exceeded handler — provided by slowapi but we wrap it
    from .rate_limit import RateLimitExceeded

    @app.exception_handler(RateLimitExceeded)
    async def rate_limit_exc(request: Request, exc: RateLimitExceeded):
        return JSONResponse(
            status_code=429,
            headers={"Retry-After": "60"},
            content=ErrorEnvelope(
                error_code="rate_limited",
                message="rate limit exceeded",
                detail={"limit": str(exc.detail) if hasattr(exc, "detail") else str(exc)},
            ).model_dump(mode="json"),
        )
