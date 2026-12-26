"""Persistent SSE event bus with monotonic event IDs, replay, retention, and secret redaction."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

from app.database.sqlite import SQLitePersistenceBackend
from app.safety.redaction import get_redactor
from app.schemas import utc_now_iso


@dataclass
class EventMessage:
    id: int
    event_type: str
    payload: dict[str, Any]
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "event_type": self.event_type,
            "payload": self.payload,
            "created_at": self.created_at,
        }

    def format_sse(self) -> str:
        data = json.dumps(self.to_dict(), ensure_ascii=True, default=str)
        return f"id: {self.id}\nevent: {self.event_type}\ndata: {data}\n\n"


class EventBus:
    """Persists events in SQLite and fans them out to live SSE subscribers."""

    def __init__(
        self,
        db: SQLitePersistenceBackend,
        *,
        max_events: int = 5000,
        heartbeat_seconds: float = 15.0,
    ) -> None:
        self.db = db
        self.max_events = max_events
        self.heartbeat_seconds = heartbeat_seconds
        self._subscribers: set[asyncio.Queue[EventMessage]] = set()

    async def publish(self, event_type: str, payload: dict[str, Any] | None = None) -> EventMessage:
        redacted = get_redactor().redact_value(payload or {})
        created_at = utc_now_iso()
        event_id = await self.db.execute_insert_rowid(
            "INSERT INTO sse_events (event_type, payload_json, created_at) VALUES (?, ?, ?)",
            (event_type, json.dumps(redacted, default=str), created_at),
        )
        msg = EventMessage(
            id=event_id,
            event_type=event_type,
            payload=redacted,
            created_at=created_at,
        )
        # Bounded retention pruning periodically
        if event_id % 100 == 0:
            await self.prune()

        stale: list[asyncio.Queue[EventMessage]] = []
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(msg)
            except asyncio.QueueFull:
                stale.append(queue)
        for queue in stale:
            self._subscribers.discard(queue)
        return msg

    async def prune(self) -> None:
        await self.db.execute(
            """
            DELETE FROM sse_events
            WHERE id NOT IN (
                SELECT id FROM sse_events ORDER BY id DESC LIMIT ?
            )
            """,
            (self.max_events,),
        )

    async def replay_since(self, last_event_id: int, *, limit: int = 200) -> list[EventMessage]:
        rows = await self.db.fetch_all(
            """
            SELECT id, event_type, payload_json, created_at
            FROM sse_events
            WHERE id > ?
            ORDER BY id ASC
            LIMIT ?
            """,
            (last_event_id, limit),
        )
        return [
            EventMessage(
                id=int(r["id"]),
                event_type=str(r["event_type"]),
                payload=json.loads(r["payload_json"]),
                created_at=str(r["created_at"]),
            )
            for r in rows
        ]

    async def recent(self, *, limit: int = 100) -> list[EventMessage]:
        rows = await self.db.fetch_all(
            """
            SELECT id, event_type, payload_json, created_at
            FROM sse_events
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,),
        )
        items = [
            EventMessage(
                id=int(r["id"]),
                event_type=str(r["event_type"]),
                payload=json.loads(r["payload_json"]),
                created_at=str(r["created_at"]),
            )
            for r in rows
        ]
        items.reverse()
        return items

    async def subscribe(
        self,
        *,
        last_event_id: int | None = None,
        max_messages: int | None = None,
    ) -> AsyncIterator[str]:
        queue: asyncio.Queue[EventMessage] = asyncio.Queue(maxsize=256)
        self._subscribers.add(queue)
        sent = 0
        try:
            if last_event_id is not None and last_event_id >= 0:
                for event in await self.replay_since(last_event_id):
                    yield event.format_sse()
                    sent += 1
                    if max_messages is not None and sent >= max_messages:
                        return
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=self.heartbeat_seconds)
                    yield event.format_sse()
                    sent += 1
                    if max_messages is not None and sent >= max_messages:
                        return
                except TimeoutError:
                    yield f": heartbeat {utc_now_iso()}\n\n"
        finally:
            self._subscribers.discard(queue)
