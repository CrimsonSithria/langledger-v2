"""@observe decorator: tag any function call as a LangLedger event."""
from __future__ import annotations

import functools
import inspect
import logging
import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any, TypeVar

from .client import LangledgerClient
from .context import new_span

logger = logging.getLogger(__name__)

F = TypeVar("F", bound=Callable[..., Any])


def observe(
    client: LangledgerClient,
    event_type: str = "agent_decision",
    *,
    model_name: str | None = None,
    tenant_id: str | None = None,
    capture_args: bool = True,
    capture_result: bool = True,
    metadata: dict | None = None,
) -> Callable[[F], F]:
    """
    Decorator that records each call as a LangLedger event.

    - Sync and async functions both supported (detects via inspect.iscoroutinefunction).
    - Automatically inherits trace/span from the contextvar; if no active trace,
      creates a new top-level one.
    - capture_args=True records positional args (by index) and kwargs in input_payload.
      Non-JSON-serializable args are stringified.
    - capture_result=True records the return value in output_payload. If the return
      isn't JSON-serializable, its repr() is stored under {"_repr": ...}.
    - On exception: emits an event with output_payload={"_error": str(exc), "_type": ExcType}
      and re-raises. The audit log records the failure.
    """
    base_metadata = dict(metadata or {})

    def _decorator(fn: F) -> F:
        is_coro = inspect.iscoroutinefunction(fn)

        def _make_input(args: tuple, kwargs: dict) -> dict:
            if not capture_args:
                return {}
            return {
                "args": [_serializable(a) for a in args],
                "kwargs": {k: _serializable(v) for k, v in kwargs.items()},
            }

        def _make_output(result: Any) -> dict:
            if not capture_result:
                return {}
            return {"result": _serializable(result)}

        def _make_error_output(exc: BaseException) -> dict:
            return {
                "_error": str(exc),
                "_type": exc.__class__.__name__,
            }

        meta = dict(base_metadata)
        meta.setdefault("function", f"{fn.__module__}.{fn.__qualname__}")

        if is_coro:
            @functools.wraps(fn)
            async def awrapper(*args, **kwargs):
                with new_span() as (tid, sid):
                    start = time.perf_counter()
                    err: BaseException | None = None
                    result: Any = None
                    try:
                        result = await fn(*args, **kwargs)
                        return result
                    except BaseException as e:
                        err = e
                        raise
                    finally:
                        latency_ms = int((time.perf_counter() - start) * 1000)
                        out = _make_error_output(err) if err else _make_output(result)
                        # Audit must NEVER mask the user's original exception. If audit
                        # raises (FailMode.CLOSED) and the user's fn already raised, we
                        # chain and let the original propagate. Only when there is no
                        # active user exception do we let audit failures surface.
                        try:
                            await client.aingest(
                                trace_id=tid,
                                span_id=sid,
                                parent_span_id=_resolve_parent(),
                                event_type=event_type,
                                input_payload=_make_input(args, kwargs),
                                output_payload=out,
                                timestamp=datetime.now(timezone.utc),
                                model_name=model_name,
                                tenant_id=tenant_id,
                                metadata=meta,
                                latency_ms=latency_ms,
                            )
                        except Exception as audit_exc:
                            if err is not None:
                                audit_exc.__context__ = err
                                logger.warning(
                                    "langledger audit failed while user exception active: %s",
                                    audit_exc,
                                )
                            else:
                                raise
            return awrapper  # type: ignore[return-value]

        @functools.wraps(fn)
        def swrapper(*args, **kwargs):
            with new_span() as (tid, sid):
                start = time.perf_counter()
                err: BaseException | None = None
                result: Any = None
                try:
                    result = fn(*args, **kwargs)
                    return result
                except BaseException as e:
                    err = e
                    raise
                finally:
                    latency_ms = int((time.perf_counter() - start) * 1000)
                    out = _make_error_output(err) if err else _make_output(result)
                    try:
                        client.ingest(
                            trace_id=tid,
                            span_id=sid,
                            parent_span_id=_resolve_parent(),
                            event_type=event_type,
                            input_payload=_make_input(args, kwargs),
                            output_payload=out,
                            timestamp=datetime.now(timezone.utc),
                            model_name=model_name,
                            tenant_id=tenant_id,
                            metadata=meta,
                            latency_ms=latency_ms,
                        )
                    except Exception as audit_exc:
                        if err is not None:
                            audit_exc.__context__ = err
                            logger.warning(
                                "langledger audit failed while user exception active: %s",
                                audit_exc,
                            )
                        else:
                            raise
        return swrapper  # type: ignore[return-value]

    return _decorator


def _resolve_parent() -> str | None:
    """Inside new_span the current_span_id was already updated to OUR span.
    The parent is the one captured by new_span (which we don't have here).
    Return None for now — new_span doesn't expose the prior span. Most LLM
    audit traces don't require strict parent linkage for the top-level call.
    """
    # Future: extend new_span() to also surface the prior span_id.
    return None


def _serializable(v: Any) -> Any:
    """Best-effort JSON-safe conversion. Falls back to repr for exotic types."""
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if isinstance(v, (list, tuple)):
        return [_serializable(x) for x in v]
    if isinstance(v, dict):
        return {str(k): _serializable(val) for k, val in v.items()}
    # Pydantic models, dataclasses, etc.
    if hasattr(v, "model_dump"):
        try:
            return v.model_dump()
        except Exception:
            pass
    if hasattr(v, "__dict__"):
        try:
            return {k: _serializable(val) for k, val in vars(v).items() if not k.startswith("_")}
        except Exception:
            pass
    return repr(v)
