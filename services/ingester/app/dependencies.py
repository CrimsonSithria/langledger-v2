"""FastAPI dependencies shared by routers."""
from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import Request

from .auth import ApiKeyContext, get_api_key_context, require_api_key

if TYPE_CHECKING:
    from anchors.common.interface import AnchorBackend


def get_anchor(request: Request) -> AnchorBackend:
    """Return the AnchorBackend stored on app.state by the lifespan."""
    return request.app.state.anchor


__all__ = [
    "get_anchor",
    "require_api_key",
    "get_api_key_context",
    "ApiKeyContext",
]
