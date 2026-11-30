"""``GET /conversations/{id}/events`` (ADR-031 Part 3, ADR-003's resumable stream).

Stored events after ``Last-Event-ID`` (the whole history without it), oldest first, each with its
id and projected for the customer; then new ones, read every ``poll``. Each read takes a short
connection, so an open stream holds none between polls. A keepalive comment goes out after
``keepalive`` with nothing sent. After ``max_lifetime`` the stream ends and the client reconnects
with a fresh token: a revoked user loses access within one lifetime (ADR-003).
"""

import asyncio
import time
import uuid
from collections.abc import AsyncIterator, Callable

from sqlalchemy.ext.asyncio import AsyncEngine

from agent.api.projection import customer_view
from agent.api.settings import StreamSettings
from agent.api.turn_stream import sse
from agent.db.conversations import events_after

KEEPALIVE = b": keepalive\n\n"


async def stream_events(
    engine: AsyncEngine,
    conversation: uuid.UUID,
    after: int,
    settings: StreamSettings,
    *,
    monotonic: Callable[[], float] = time.monotonic,
) -> AsyncIterator[bytes]:
    started = last_sent = monotonic()
    lifetime = settings.max_lifetime.total_seconds()
    while True:
        async with engine.connect() as conn:  # held for one read only
            rows = await events_after(conn, conversation, after, settings.batch)
        for event_id, kind, payload in rows:
            after = event_id
            view = customer_view(kind, payload)
            if view is not None:
                yield sse(kind, view, event_id)
                last_sent = monotonic()
        now = monotonic()
        if now - started >= lifetime:
            return
        if len(rows) == settings.batch:
            continue  # more are waiting: read on before sleeping
        if now - last_sent >= settings.keepalive.total_seconds():
            yield KEEPALIVE
            last_sent = now
        await asyncio.sleep(min(settings.poll.total_seconds(), lifetime - (now - started)))
