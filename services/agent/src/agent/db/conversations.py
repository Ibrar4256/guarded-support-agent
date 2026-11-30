"""A customer's conversations, for the chat API (ADR-031). The API never creates a customer:
who the customers are is the deploy-time seed's decision (ADR-019)."""

import uuid
from datetime import datetime

from sqlalchemy import exists, insert, select
from sqlalchemy.ext.asyncio import AsyncConnection

from agent.db.schema import conversations, customers


async def customer_exists(conn: AsyncConnection, user: str) -> bool:
    return bool(await conn.scalar(select(exists().where(customers.c.id == user))))


async def create_conversation(conn: AsyncConnection, user: str, conversation: uuid.UUID) -> None:
    await conn.execute(insert(conversations).values(id=conversation, user_id=user))


async def list_conversations(conn: AsyncConnection, user: str) -> list[tuple[uuid.UUID, datetime]]:
    """The user's own conversations, newest first."""
    rows = await conn.execute(
        select(conversations.c.id, conversations.c.created_at)
        .where(conversations.c.user_id == user)
        .order_by(conversations.c.created_at.desc(), conversations.c.id)
    )
    return [(row.id, row.created_at) for row in rows]
