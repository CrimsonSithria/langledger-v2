"""LangLedger — tamper-evident audit logging for LLM applications."""
from .client import LangledgerClient, FailMode
from .decorator import observe
from .context import current_trace_id, current_span_id, new_span
from .errors import (
    LangledgerError,
    IngestError,
    NetworkError,
    ValidationError,
)

__version__ = "2.0.0a0"
__all__ = [
    "LangledgerClient",
    "FailMode",
    "observe",
    "current_trace_id",
    "current_span_id",
    "new_span",
    "LangledgerError",
    "IngestError",
    "NetworkError",
    "ValidationError",
]
