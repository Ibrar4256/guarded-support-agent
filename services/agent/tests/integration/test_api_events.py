"""The conversation event stream (ADR-031 Part 3; ADR-003's resumable stream): stored events after
``Last-Event-ID``, projected for the customer, then new ones as they're written, polled; closed
after its lifetime, holding no database connection between polls."""

import asyncio
import json
import time
import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from typing import Any

import httpx
import pytest
from agent_testing.scripted_llm import ScriptedLLM
from sqlalchemy import Engine, insert
from sqlalchemy.ext.asyncio import AsyncEngine
from test_api_messages import BOUND, STREAM, Event, bearer, parse, serving
from worker_world import World

from agent.db.schema import events

SECRET_PATTERN = "C02_SECRET_PATTERN_ID"
SECRET_ACTION = "act_secret_internal_id"


def write(world: World, conversation: uuid.UUID, kind: str, payload: dict[str, Any]) -> int:
    with world.transaction() as connection:
        inserted = connection.execute(
            insert(events)
            .values(conversation_id=conversation, kind=kind, payload=payload)
            .returning(events.c.id)
        )
        return int(inserted.scalar_one())


def completed(lines: list[str]) -> list[Event]:
    """The events fully received so far: an event ends at a blank line."""
    data = [line for line in lines if not line.startswith(":")]
    end = max((i for i, line in enumerate(data) if line == ""), default=-1)
    return parse(data[: end + 1])


async def read_all(
    http: httpx.AsyncClient, conversation: uuid.UUID, user: str, last: int | None = None
) -> tuple[httpx.Response, list[Event], bytes]:
    headers = bearer(user)
    if last is not None:
        headers["Last-Event-ID"] = str(last)
    # Bounded: keepalives would keep a stream that never ends alive past any read timeout.
    async with (
        asyncio.timeout(BOUND),
        http.stream("GET", f"/conversations/{conversation}/events", headers=headers) as r,
    ):
        raw = await r.aread()
    is_stream = r.headers.get("content-type", "").startswith("text/event-stream")
    return (
        r,
        parse([line for line in raw.decode().splitlines() if not line.startswith(":")])
        if is_stream
        else [],
        raw,
    )


async def test_history_is_projected_for_the_customer(
    world: World, async_runtime_engine: AsyncEngine
) -> None:
    conversation = world.add_conversation()
    ids = [
        write(
            world,
            conversation,
            "customer_message",
            {"text": "hi", "c02": [SECRET_PATTERN], "c02_version": "c02-v1"},
        ),
        write(world, conversation, "reply", {"template": "try_again", "cause": "provider"}),
        write(world, conversation, "pending_review", {"action_id": SECRET_ACTION}),
        write(world, conversation, "internal_note", {"text": "for operators only"}),
        write(world, conversation, "escalated", {"template": "needs_person"}),
    ]
    async with serving(async_runtime_engine, ScriptedLLM([])) as http:
        response, streamed, raw = await read_all(http, conversation, world.user)

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-cache"
    assert [(e.id, e.kind, e.data) for e in streamed] == [
        (ids[0], "customer_message", {"text": "hi"}),
        (ids[1], "reply", {"template": "try_again"}),
        (ids[2], "pending_review", {}),
        (ids[4], "escalated", {"template": "needs_person"}),
    ]
    for secret in (SECRET_PATTERN.encode(), SECRET_ACTION.encode(), b"cause", b"operators"):
        assert secret not in raw


async def test_resuming_from_an_id_gives_no_duplicate_and_no_gap(
    world: World, async_runtime_engine: AsyncEngine
) -> None:
    conversation = world.add_conversation()
    ids = [write(world, conversation, "reply", {"text": f"reply {n}"}) for n in range(3)]
    async with serving(async_runtime_engine, ScriptedLLM([])) as http:
        _, streamed, _ = await read_all(http, conversation, world.user, last=ids[0])
    assert [e.id for e in streamed] == ids[1:]


async def test_more_events_than_one_batch_all_arrive_in_order(
    world: World, async_runtime_engine: AsyncEngine
) -> None:
    conversation = world.add_conversation()
    ids = [write(world, conversation, "reply", {"text": f"reply {n}"}) for n in range(7)]
    small = replace(STREAM, batch=3)
    async with serving(async_runtime_engine, ScriptedLLM([]), stream=small) as http:
        _, streamed, _ = await read_all(http, conversation, world.user)
    assert [e.id for e in streamed] == ids


async def test_an_event_written_while_the_stream_is_open_arrives(
    world: World, async_runtime_engine: AsyncEngine
) -> None:
    conversation = world.add_conversation()
    first = write(world, conversation, "reply", {"text": "first"})
    long = replace(STREAM, max_lifetime=timedelta(seconds=BOUND))
    seen: list[Event] = []
    async with (
        serving(async_runtime_engine, ScriptedLLM([]), stream=long) as http,
        http.stream(
            "GET", f"/conversations/{conversation}/events", headers=bearer(world.user)
        ) as response,
    ):
        lines: list[str] = []
        written: int | None = None
        async with asyncio.timeout(BOUND):
            async for line in response.aiter_lines():
                lines.append(line)
                seen = completed(lines)
                if written is None and [e.id for e in seen] == [first]:
                    # A refund outcome, as the worker writes it, while the stream is open.
                    written = await asyncio.to_thread(
                        write,
                        world,
                        conversation,
                        "reply",
                        {
                            "template": "refund_issued",
                            "order_id": "o1",
                            "amount_minor": 100,
                            "currency": "USD",
                        },
                    )
                if written is not None and written in [e.id for e in seen]:
                    break
    assert [(e.id, e.data.get("template")) for e in seen] == [
        (first, None),
        (written, "refund_issued"),
    ]


async def test_the_stream_closes_at_its_lifetime_and_keeps_idle_proxies_awake(
    world: World, async_runtime_engine: AsyncEngine
) -> None:
    conversation = world.add_conversation()
    short = replace(STREAM, max_lifetime=timedelta(seconds=1), keepalive=timedelta(seconds=0.3))
    async with serving(async_runtime_engine, ScriptedLLM([]), stream=short) as http:
        started = time.monotonic()
        _, streamed, raw = await read_all(http, conversation, world.user)
        elapsed = time.monotonic() - started
    assert streamed == []
    assert 0.9 <= elapsed < BOUND
    assert b": keepalive" in raw


async def test_an_open_stream_holds_no_database_connection_between_polls(
    world: World, async_runtime_engine: AsyncEngine
) -> None:
    conversation = world.add_conversation()
    first = write(world, conversation, "reply", {"text": "first"})
    slow = replace(
        STREAM,
        poll=timedelta(seconds=5),
        max_lifetime=timedelta(seconds=BOUND),
    )
    pool = async_runtime_engine.sync_engine.pool
    async with (
        serving(async_runtime_engine, ScriptedLLM([]), stream=slow) as http,
        http.stream(
            "GET", f"/conversations/{conversation}/events", headers=bearer(world.user)
        ) as response,
    ):
        lines: list[str] = []
        async with asyncio.timeout(BOUND):
            async for line in response.aiter_lines():
                lines.append(line)
                if [e.id for e in completed(lines)] == [first]:
                    break
        await asyncio.sleep(0.2)  # the stream is between polls now
        assert pool.checkedout() == 0  # type: ignore[attr-defined]


@pytest.fixture
def other(owner_engine: Engine) -> Iterator[World]:
    world = World(owner_engine)
    try:
        yield world
    finally:
        world.teardown()


async def test_refusals_say_no_more_than_they_must(
    world: World, other: World, async_runtime_engine: AsyncEngine
) -> None:
    foreign = other.add_conversation()
    write(other, foreign, "reply", {"text": "not yours"})
    async with serving(async_runtime_engine, ScriptedLLM([])) as http:
        missing, _, missing_raw = await read_all(http, uuid.uuid4(), world.user)
        theirs, _, theirs_raw = await read_all(http, foreign, world.user)
        reviewer = await http.get(
            f"/conversations/{foreign}/events", headers=bearer(world.user, "reviewer")
        )
        stranger = await http.get(
            f"/conversations/{foreign}/events",
            headers=bearer(f"user_unknown_{uuid.uuid4().hex[:8]}"),
        )
        bad_id = await http.get(
            f"/conversations/{world.add_conversation()}/events",
            headers={**bearer(world.user), "Last-Event-ID": "not-a-number"},
        )
        anonymous = await http.get(f"/conversations/{foreign}/events")
    assert (missing.status_code, theirs.status_code) == (404, 404)
    assert missing_raw == theirs_raw == b'{"error":"not_found"}'
    assert (reviewer.status_code, json.loads(reviewer.content)) == (403, {"error": "wrong_role"})
    assert (stranger.status_code, json.loads(stranger.content)) == (403, {"error": "no_account"})
    assert (bad_id.status_code, json.loads(bad_id.content)) == (422, {"error": "invalid_request"})
    assert anonymous.status_code == 401
