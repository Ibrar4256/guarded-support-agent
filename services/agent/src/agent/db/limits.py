"""The chat API's limits (ADR-031 Part 4): a customer's own message rate and token budget, and
the global ceiling shared by every user. Every count is read fresh each turn start; nothing here
is cached, so it survives restarts and counts every process.
"""

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncConnection

from agent.db.schema import conversations, events, llm_calls
from agent.db.turns import CUSTOMER_MESSAGE
from agent.llm.types import UsageCompleteness


def day_start(now: datetime) -> datetime:
    """Midnight UTC of ``now``'s date (ADR-031 Part 4: the day boundary is UTC)."""
    return now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)


def until_next_day(now: datetime) -> timedelta:
    """Seconds (rounded up) until the UTC day rolls over, for a 429's ``Retry-After``."""
    return day_start(now) + timedelta(days=1) - now.astimezone(UTC)


# ADR-028's one token per byte: a call the provider didn't fully count has no usable token
# figures (the schema's own CHECK makes them NULL), so its prompt and output bytes stand in for
# them, an over-count rather than a silent gap.
TOKEN_AMOUNT = case(
    (
        llm_calls.c.usage_completeness == UsageCompleteness.NONE.value,
        llm_calls.c.prompt_chars + llm_calls.c.output_chars,
    ),
    else_=llm_calls.c.input_tokens + llm_calls.c.output_tokens,
)


async def user_message_count(conn: AsyncConnection, user: str, since: datetime) -> int:
    """This user's customer_message events, across every one of their conversations, since
    ``since``."""
    their_conversations = select(conversations.c.id).where(conversations.c.user_id == user)
    return (
        await conn.scalar(
            select(func.count())
            .select_from(events)
            .where(
                events.c.conversation_id.in_(their_conversations),
                events.c.kind == CUSTOMER_MESSAGE,
                events.c.created_at >= since,
            )
        )
    ) or 0


async def user_token_count(conn: AsyncConnection, user: str, since: datetime) -> int:
    """This user's model tokens, every purpose, since ``since``."""
    their_conversations = select(conversations.c.id).where(conversations.c.user_id == user)
    return (
        await conn.scalar(
            select(func.coalesce(func.sum(TOKEN_AMOUNT), 0)).where(
                llm_calls.c.conversation_id.in_(their_conversations),
                llm_calls.c.created_at >= since,
            )
        )
    ) or 0


async def provider_token_counts(conn: AsyncConnection, since: datetime) -> Mapping[str, int]:
    """Every provider's model tokens since ``since``, across every user: the global ceiling."""
    rows = await conn.execute(
        select(llm_calls.c.provider, func.sum(TOKEN_AMOUNT))
        .where(llm_calls.c.created_at >= since)
        .group_by(llm_calls.c.provider)
    )
    return {provider: int(total) for provider, total in rows}
