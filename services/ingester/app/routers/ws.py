"""WebSocket /ws/events — broadcast newly-ingested events to all connected clients."""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

logger = logging.getLogger(__name__)
router = APIRouter(tags=["websocket"])

_clients: set[WebSocket] = set()
_lock = asyncio.Lock()


async def broadcast_event(payload: dict[str, Any]) -> None:
    """Best-effort broadcast. Failures are logged but do NOT abort other sends.

    The lock is held only to snapshot the client set, NOT during sends — a slow
    or hung client must not block other sends or new connection registrations.
    """
    async with _lock:
        snapshot = list(_clients)
    dead: list[WebSocket] = []
    for ws in snapshot:
        try:
            await ws.send_json(payload)
        except Exception as e:
            logger.warning("ws send failed, dropping client: %s", e)
            dead.append(ws)
    if dead:
        async with _lock:
            for ws in dead:
                _clients.discard(ws)


@router.websocket("/ws/events")
async def ws_events(websocket: WebSocket) -> None:
    await websocket.accept()
    async with _lock:
        _clients.add(websocket)
    try:
        # No incoming protocol — just hold the connection open
        while True:
            await websocket.receive_text()  # ignore client messages
    except WebSocketDisconnect:
        pass
    finally:
        async with _lock:
            _clients.discard(websocket)
