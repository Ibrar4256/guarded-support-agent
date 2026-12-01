"""A customer's conversations, for the chat API (ADR-031). The API never creates a customer:
who the customers are is the deploy-time seed's decision (ADR-019)."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import exists, func, insert, select, true
from sqlalchemy.ext.asyncio import AsyncConnection

from agent.db.proposal import PENDING_REVIEW
from agent.db.schema import conversations, customers, events
from agent.db.turns import REPLY

OUTCOME_KINDS = (REPLY, PENDING_REVIEW)


async def customer_exists(conn: AsyncConnection, user: str) -> bool:
    return bool(await conn.scalar(select(exists().where(customers.c.id == user))))


async def create_conversation(conn: AsyncConnection, user: str, conversation: uuid.UUID) -> None:
    await conn.execute(insert(conversations).values(id=conversation, user_id=user))


async def list_conversations(
    conn: AsyncConnection, user: str
) -> list[tuple[uuid.UUID, datetime, str | None, dict[str, Any] | None]]:
    """The user's own conversations, newest first, each with its latest event (a chat list
    preview, ADR-031 addendum) — the kind/payload are the caller's to project through
    ``customer_view``, same as any other event; a conversation with nothing stored yet gets
    ``(None, None)``."""
    latest_event = (
        select(events.c.kind, events.c.payload)
        .where(events.c.conversation_id == conversations.c.id)
        .order_by(events.c.id.desc())
        .limit(1)
        .lateral("latest_event")
    )
    rows = await conn.execute(
        select(
            conversations.c.id,
            conversations.c.created_at,
            latest_event.c.kind,
            latest_event.c.payload,
        )
        .select_from(conversations.outerjoin(latest_event, true()))
        .where(conversations.c.user_id == user)
        .order_by(conversations.c.created_at.desc(), conversations.c.id)
    )
    return [(row.id, row.created_at, row.kind, row.payload) for row in rows]


async def last_event_id(conn: AsyncConnection, conversation: uuid.UUID) -> int:
    """The conversation's newest event id, or 0: taken before a turn starts, so the events the
    turn stores are the ones after it (ADR-031)."""
    newest = await conn.scalar(
        select(func.max(events.c.id)).where(events.c.conversation_id == conversation)
    )
    return int(newest or 0)


async def turn_outcome_events(
    conn: AsyncConnection, conversation: uuid.UUID, run: uuid.UUID, after: int
) -> list[tuple[int, str, dict[str, Any]]]:
    """What a turn stored for the customer: its run's replies and pending-review events after
    ``after``, in order."""
    rows = await conn.execute(
        select(events.c.id, events.c.kind, events.c.payload)
        .where(
            events.c.conversation_id == conversation,
            events.c.run_id == run,
            events.c.id > after,
            events.c.kind.in_(OUTCOME_KINDS),
        )
        .order_by(events.c.id)
    )
    return [(row.id, row.kind, dict(row.payload)) for row in rows]


async def events_after(
    conn: AsyncConnection, conversation: uuid.UUID, after: int, limit: int
) -> list[tuple[int, str, dict[str, Any]]]:
    """The conversation's stored events after ``after``, oldest first, at most ``limit``."""
    rows = await conn.execute(
        select(events.c.id, events.c.kind, events.c.payload)
        .where(events.c.conversation_id == conversation, events.c.id > after)
        .order_by(events.c.id)
        .limit(limit)
    )
    return [(row.id, row.kind, dict(row.payload)) for row in rows]
