"""
Real-time event broadcaster via WebSocket.
Agents call emit() to push activity to the frontend office visualization.
"""
import asyncio
import json
import logging
from datetime import datetime
from typing import Any

logger = logging.getLogger(__name__)

_connections: set[Any] = set()


def register(ws):
    _connections.add(ws)


def unregister(ws):
    _connections.discard(ws)


def emit(event_type: str, agent: str, module: str, **kwargs):
    """
    Fire-and-forget event dispatch from sync code (crew agents).
    Schedules broadcast on the running event loop.
    """
    payload = {
        "type": event_type,
        "agent": agent,
        "module": module,
        "ts": datetime.utcnow().isoformat(),
        **kwargs,
    }
    try:
        loop = asyncio.get_event_loop()
        if loop.is_running():
            loop.call_soon_threadsafe(
                lambda: asyncio.ensure_future(_broadcast(payload))
            )
    except Exception as exc:
        logger.debug("emit error (no loop?): %s", exc)


async def emit_async(event_type: str, agent: str, module: str, **kwargs):
    """Async version for use in async context."""
    payload = {
        "type": event_type,
        "agent": agent,
        "module": module,
        "ts": datetime.utcnow().isoformat(),
        **kwargs,
    }
    await _broadcast(payload)


async def _broadcast(payload: dict):
    if not _connections:
        return
    data = json.dumps(payload, ensure_ascii=False)
    dead = set()
    for ws in _connections:
        try:
            await ws.send_text(data)
        except Exception:
            dead.add(ws)
    _connections.difference_update(dead)
