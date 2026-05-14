"""FastAPI dependencies shared by routers."""
from __future__ import annotations
from typing import TYPE_CHECKING
from fastapi import Request

if TYPE_CHECKING:
    from anchors.common.interface import AnchorBackend


def get_anchor(request: Request) -> "AnchorBackend":
    """Return the AnchorBackend stored on app.state by the lifespan."""
    return request.app.state.anchor
