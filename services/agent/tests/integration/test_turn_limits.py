"""A customer's own limits and the demo's shared ceiling, checked in the turn-start transaction
before the message is saved (ADR-031 Part 4). The counting itself is tested against the
database directly in test_db_limits.py; this proves the wiring: the right reason, and that a
rejected attempt leaves no trace.
"""

import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import insert
from turn_helpers import SETTINGS
from worker_world import World

from agent.db.clock import DATABASE_CLOCK
from agent.db.schema import events, llm_calls
from agent.db.turns import CUSTOMER_MESSAGE
from agent.turn.start import LimitExceeded, TurnStart, start_turn


def now() -> datetime:
    return datetime.now(UTC)


async def start(engine: Any, world: World, conversation: uuid.UUID, settings: Any) -> TurnStart:
    return await start_turn(
        engine,
        settings,
        conversation_id=conversation,
        user=world.user,
        message="hi",
        clock=DATABASE_CLOCK,
        new_id=uuid.uuid4,
    )


def add_message(world: World, conversation: uuid.UUID, at: datetime) -> None:
    with world.transaction() as connection:
        connection.execute(
            insert(events).values(
                conversation_id=conversation,
                run_id=None,
                kind=CUSTOMER_MESSAGE,
                payload={"text": "hi", "c02": [], "c02_version": "c02-v1"},
                created_at=at,
            )
        )


def add_call(
    world: World, conversation: uuid.UUID, at: datetime, *, provider: str, tokens: int
) -> None:
    with world.transaction() as connection:
        connection.execute(
            insert(llm_calls).values(
                conversation_id=conversation,
                run_id=uuid.uuid4(),
                turn_id=uuid.uuid4(),
                step=1,
                purpose="turn",
                provider=provider,
                model="test-model",
                attempts=1,
                outcome="ok",
                input_tokens=tokens,
                output_tokens=0,
                usage_completeness="full",
                prompt_chars=tokens,
                output_chars=0,
                latency_ms=900,
                created_at=at,
            )
        )


def nothing_saved(world: World, conversation: uuid.UUID, before: int) -> bool:
    return (
        world.conversation(conversation).active_turn_id is None
        and len(world.conversation_events(conversation)) == before
    )


async def test_a_message_past_the_per_minute_rate_is_rejected_and_nothing_is_saved(
    world: World, async_runtime_engine: Any
) -> None:
    settings = replace(SETTINGS, messages_per_minute=2)
    conversation = world.add_conversation()
    add_message(world, conversation, now() - timedelta(seconds=30))
    add_message(world, conversation, now() - timedelta(seconds=10))
    before = len(world.conversation_events(conversation))

    with pytest.raises(LimitExceeded) as excinfo:
        await start(async_runtime_engine, world, conversation, settings)

    assert excinfo.value.reason == "rate"
    assert excinfo.value.retry_after == timedelta(minutes=1)
    assert nothing_saved(world, conversation, before)


async def test_one_message_under_the_per_minute_rate_is_accepted(
    world: World, async_runtime_engine: Any
) -> None:
    settings = replace(SETTINGS, messages_per_minute=2)
    conversation = world.add_conversation()
    add_message(world, conversation, now() - timedelta(seconds=30))

    started = await start(async_runtime_engine, world, conversation, settings)

    assert started.ids.conversation_id == conversation


async def test_a_message_past_the_daily_message_limit_is_rejected(
    world: World, async_runtime_engine: Any
) -> None:
    settings = replace(SETTINGS, messages_per_minute=1000, messages_per_day=2)
    conversation = world.add_conversation()
    add_message(world, conversation, now() - timedelta(minutes=10))
    add_message(world, conversation, now() - timedelta(minutes=20))
    before = len(world.conversation_events(conversation))

    with pytest.raises(LimitExceeded) as excinfo:
        await start(async_runtime_engine, world, conversation, settings)

    assert excinfo.value.reason == "daily"
    assert nothing_saved(world, conversation, before)


async def test_a_message_past_the_daily_token_limit_is_rejected(
    world: World, async_runtime_engine: Any
) -> None:
    settings = replace(SETTINGS, messages_per_minute=1000, user_tokens_per_day=100)
    conversation = world.add_conversation()
    add_call(world, conversation, now() - timedelta(minutes=10), provider="groq", tokens=150)
    before = len(world.conversation_events(conversation))

    with pytest.raises(LimitExceeded) as excinfo:
        await start(async_runtime_engine, world, conversation, settings)

    assert excinfo.value.reason == "daily"
    assert nothing_saved(world, conversation, before)


async def test_a_message_past_the_demo_reserve_is_rejected_even_for_a_different_user(
    world: World, async_runtime_engine: Any
) -> None:
    other = World(world.owner)
    try:
        settings = replace(SETTINGS, messages_per_minute=1000, demo_reserve_tokens={"groq": 100})
        conversation = world.add_conversation()
        add_call(
            other,
            other.add_conversation(),
            now() - timedelta(minutes=10),
            provider="groq",
            tokens=150,
        )
        before = len(world.conversation_events(conversation))

        with pytest.raises(LimitExceeded) as excinfo:
            await start(async_runtime_engine, world, conversation, settings)

        assert excinfo.value.reason == "demo_budget"
        assert nothing_saved(world, conversation, before)
    finally:
        other.teardown()


async def test_under_every_limit_a_message_is_accepted(
    world: World, async_runtime_engine: Any
) -> None:
    settings = replace(
        SETTINGS,
        messages_per_minute=6,
        messages_per_day=60,
        user_tokens_per_day=20_000,
        demo_reserve_tokens={"groq": 1_000_000},
    )
    conversation = world.add_conversation()

    started = await start(async_runtime_engine, world, conversation, settings)

    assert started.ids.conversation_id == conversation
