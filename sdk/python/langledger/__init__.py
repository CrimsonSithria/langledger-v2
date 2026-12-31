"""LangLedger — tamper-evident audit logging for LLM applications."""
from .client import FailMode, LangledgerClient
from .context import current_span_id, current_trace_id, new_span
from .decorator import observe
from .errors import (
    IngestError,
    LangledgerError,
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
