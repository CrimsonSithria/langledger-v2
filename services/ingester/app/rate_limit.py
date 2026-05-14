"""Rate limiting using slowapi (limits + per-IP/key keyfunc).

- Authenticated endpoints: key by x-langledger-api-key (per-key bucket).
- Unauthenticated endpoints (e.g. public verify, OTLP without key): key by IP.
- Health and /docs are exempt.
"""
from __future__ import annotations

import hashlib

from fastapi import Request
from slowapi import Limiter
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from slowapi.util import get_remote_address


def _key(request: Request) -> str:
    api_key = request.headers.get("x-langledger-api-key")
    if api_key:
        # Use the hash, not raw key, in the bucket name (defense in depth)
        return f"k:{hashlib.sha256(api_key.encode()).hexdigest()[:16]}"
    return f"ip:{get_remote_address(request)}"


# Configure at import time; main.py imports `limiter` and attaches it to app.state.
# Default storage = in-memory; for multi-replica deployments, set storage_uri
# to redis://... via env (REDIS_URL). slowapi reads it from kwargs or env.
limiter = Limiter(key_func=_key)


__all__ = ["limiter", "SlowAPIMiddleware", "RateLimitExceeded"]
