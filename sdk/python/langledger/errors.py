"""SDK exception hierarchy."""
from __future__ import annotations


class LangledgerError(Exception):
    """Base for all SDK errors."""


class NetworkError(LangledgerError):
    """Failed to reach the LangLedger ingester (connection refused, timeout, etc.)."""


class IngestError(LangledgerError):
    """The ingester returned a non-2xx response. Includes status_code + body."""

    def __init__(self, status_code: int, body: str | None = None):
        self.status_code = status_code
        self.body = body or ""
        super().__init__(f"ingest failed: HTTP {status_code} {self.body[:200]}")


class ValidationError(LangledgerError):
    """Event payload failed local validation before being sent."""
