"""The chat API's limit counts against Postgres (ADR-031 Part 4): a customer's own messages and
tokens, and the global ceiling shared by every user, each read fresh with no cache.
"""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import Engine, insert
from worker_world import World

from agent.core.lifecycle import RunStatus
from agent.db import limits
from agent.db.schema import events, llm_calls
from agent.db.turns import CUSTOMER_MESSAGE

ANCHOR = datetime(2026, 6, 15, 12, tzinfo=UTC)  # a UTC noon, nowhere near a day boundary


@pytest.fixture
def other(owner_engine: Engine) -> Iterator[World]:
    """A second customer, to prove the per-user counts don't cross and the global one does."""
    world = World(owner_engine)
    try:
        yield world
    finally:
        world.teardown()


def add_message(world: World, conversation: uuid.UUID, run: uuid.UUID, at: datetime) -> None:
    with world.transaction() as connection:
        connection.execute(
            insert(events).values(
                conversation_id=conversation,
                run_id=run,
                kind=CUSTOMER_MESSAGE,
                payload={"text": "hi", "c02": [], "c02_version": "c02-v1"},
                created_at=at,
            )
        )


def add_call(
    world: World,
    conversation: uuid.UUID,
    run: uuid.UUID,
    at: datetime,
    *,
    provider: str = "groq",
    usage_completeness: str = "full",
    input_tokens: int | None = 100,
    output_tokens: int | None = 20,
    prompt_chars: int = 400,
    output_chars: int = 80,
) -> None:
    with world.transaction() as connection:
        connection.execute(
            insert(llm_calls).values(
                conversation_id=conversation,
                run_id=run,
                turn_id=uuid.uuid4(),
                step=1,
                purpose="turn",
                provider=provider,
                model="test-model",
                attempts=1,
                outcome="ok",
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                usage_completeness=usage_completeness,
                prompt_chars=prompt_chars,
                output_chars=output_chars,
                latency_ms=900,
                created_at=at,
            )
        )


def conversation_and_run(world: World) -> tuple[uuid.UUID, uuid.UUID]:
    run = world.add_run(RunStatus.AGENT_STEP)
    return world.row(run).conversation_id, run


# --- Message counts --------------------------------------------------------------------------


async def test_messages_in_the_window_count_and_older_ones_do_not(
    world: World, async_runtime_engine: Any
) -> None:
    conversation, run = conversation_and_run(world)
    add_message(world, conversation, run, ANCHOR - timedelta(seconds=30))  # inside
    add_message(world, conversation, run, ANCHOR - timedelta(minutes=5))  # outside

    async with async_runtime_engine.connect() as conn:
        count = await limits.user_message_count(conn, world.user, ANCHOR - timedelta(minutes=1))

    assert count == 1


async def test_another_users_messages_never_count(
    world: World, other: World, async_runtime_engine: Any
) -> None:
    conversation, run = conversation_and_run(world)
    add_message(world, conversation, run, ANCHOR - timedelta(seconds=1))

    async with async_runtime_engine.connect() as conn:
        count = await limits.user_message_count(conn, other.user, ANCHOR - timedelta(minutes=1))

    assert count == 0


# --- Token counts, per user -------------------------------------------------------------------


async def test_user_tokens_sum_every_purpose(world: World, async_runtime_engine: Any) -> None:
    conversation, run = conversation_and_run(world)
    add_call(world, conversation, run, ANCHOR, input_tokens=100, output_tokens=20)
    with world.transaction() as connection:
        connection.execute(
            insert(llm_calls).values(
                conversation_id=conversation,
                run_id=run,
                turn_id=uuid.uuid4(),
                step=2,
                purpose="warrant",
                provider="groq",
                model="test-model",
                attempts=1,
                outcome="ok",
                input_tokens=50,
                output_tokens=10,
                usage_completeness="full",
                prompt_chars=200,
                output_chars=40,
                latency_ms=500,
                created_at=ANCHOR,
            )
        )

    async with async_runtime_engine.connect() as conn:
        total = await limits.user_token_count(conn, world.user, ANCHOR - timedelta(days=1))

    assert total == (100 + 20) + (50 + 10)


async def test_unreported_usage_counts_its_bytes_instead(
    world: World, async_runtime_engine: Any
) -> None:
    conversation, run = conversation_and_run(world)
    add_call(
        world,
        conversation,
        run,
        ANCHOR,
        usage_completeness="none",
        input_tokens=None,
        output_tokens=None,
        prompt_chars=400,
        output_chars=80,
    )

    async with async_runtime_engine.connect() as conn:
        total = await limits.user_token_count(conn, world.user, ANCHOR - timedelta(days=1))

    assert total == 400 + 80  # not 0: a provider that didn't count is over-counted, not free


async def test_a_call_before_the_window_does_not_count(
    world: World, async_runtime_engine: Any
) -> None:
    conversation, run = conversation_and_run(world)
    add_call(world, conversation, run, ANCHOR - timedelta(days=2))

    async with async_runtime_engine.connect() as conn:
        total = await limits.user_token_count(conn, world.user, ANCHOR - timedelta(days=1))

    assert total == 0


# --- The global ceiling, per provider ----------------------------------------------------------


async def provider_total(async_runtime_engine: Any, provider: str, since: datetime) -> int:
    async with async_runtime_engine.connect() as conn:
        totals = await limits.provider_token_counts(conn, since)
    return totals.get(provider, 0)


async def test_the_global_ceiling_sums_across_every_user(
    world: World, other: World, async_runtime_engine: Any
) -> None:
    since = ANCHOR - timedelta(days=1)
    before = await provider_total(async_runtime_engine, "groq", since)
    mine, mine_run = conversation_and_run(world)
    theirs, their_run = conversation_and_run(other)
    add_call(world, mine, mine_run, ANCHOR, input_tokens=1000, output_tokens=0)
    add_call(other, theirs, their_run, ANCHOR, input_tokens=2000, output_tokens=0)

    after = await provider_total(async_runtime_engine, "groq", since)

    assert after - before == 3000  # both users', not just the caller's own


async def test_a_different_providers_spend_is_counted_apart(
    world: World, async_runtime_engine: Any
) -> None:
    since = ANCHOR - timedelta(days=1)
    before = await provider_total(async_runtime_engine, "gemini", since)
    conversation, run = conversation_and_run(world)
    add_call(world, conversation, run, ANCHOR, provider="gemini", input_tokens=500, output_tokens=0)

    after = await provider_total(async_runtime_engine, "gemini", since)

    assert after - before == 500


# --- Day boundary ------------------------------------------------------------------------------


def test_day_start_is_utc_midnight() -> None:
    assert limits.day_start(datetime(2026, 6, 15, 23, 59, tzinfo=UTC)) == datetime(
        2026, 6, 15, 0, 0, tzinfo=UTC
    )


def test_until_next_day_is_the_remainder_of_today() -> None:
    assert limits.until_next_day(datetime(2026, 6, 15, 23, 59, tzinfo=UTC)) == timedelta(minutes=1)
