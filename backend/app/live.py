"""WebSocket fan-out to browsers."""

import asyncio
import json
import logging

from fastapi import WebSocket

log = logging.getLogger("live")


class LiveHub:
    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()
        self._lock = asyncio.Lock()

    async def add(self, ws: WebSocket) -> None:
        async with self._lock:
            self._clients.add(ws)

    async def remove(self, ws: WebSocket) -> None:
        async with self._lock:
            self._clients.discard(ws)

    @property
    def count(self) -> int:
        return len(self._clients)

    async def broadcast(self, message: dict) -> None:
        if not self._clients:
            return
        text = json.dumps(message)
        dead: list[WebSocket] = []
        for ws in list(self._clients):
            try:
                await asyncio.wait_for(ws.send_text(text), timeout=2)
            except Exception:  # slow or closed browser: drop it, it will reconnect
                dead.append(ws)
        for ws in dead:
            await self.remove(ws)
