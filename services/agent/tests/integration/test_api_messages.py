"""The turn stream (ADR-031 Parts 1 and 2): ``POST /conversations/{id}/messages`` answers with
step status, then the events the turn stored, then ``done``. Errors are decided before the
stream starts, and the turn runs in a task the response only reads from, so a client that goes
away never stops it. A real server on a free port: an in-process transport buffers responses."""

import asyncio
import json
import os
import uuid
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any

import httpx
import pytest
import uvicorn
from agent_testing.fakes import RecordingAlerter
from agent_testing.scripted_llm import ScriptedLLM, Turn, tool_call
from agent_testing.tokens import AZP, ROLE_CLAIM, SigningKey
from sqlalchemy import Engine, func, insert, select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from turn_helpers import SETTINGS, turn_deps
from worker_world import World

from agent.api.app import create_app
from agent.api.auth import StaticKeys, TokenVerifier
from agent.api.settings import StreamSettings
from agent.db.schema import conversations, events
from agent.llm.errors import ProviderUnavailable
from agent.llm.types import ChatModel, Message, ModelResponse, OnText, Purpose, ToolSchema
from agent.turn.settings import TurnSettings

KEY = SigningKey("kid-api-messages")
VERIFIER = TokenVerifier(
    StaticKeys(KEY.jwks()),
    allowed_azp=frozenset({AZP}),
    role_claim=ROLE_CLAIM,
    leeway=timedelta(seconds=5),
)
BOUND = 10.0  # seconds for any wait in these tests
STREAM = StreamSettings(
    poll=timedelta(seconds=0.1),
    max_lifetime=timedelta(seconds=1),
    keepalive=timedelta(seconds=15),
    batch=100,
)


@dataclass(frozen=True)
class Event:
    kind: str
    data: dict[str, Any]
    id: int | None


@asynccontextmanager
async def serving(
    engine: AsyncEngine,
    model: ChatModel,
    settings: TurnSettings = SETTINGS,
    stream: StreamSettings = STREAM,
) -> AsyncIterator[httpx.AsyncClient]:
    deps = turn_deps(engine, model, alerter=RecordingAlerter(), records=[], settings=settings)
    app = create_app(
        engine=engine,
        verifier=VERIFIER,
        turn_deps=deps,
        stream=stream,
        allowed_origins=frozenset({AZP}),
    )
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", lifespan="off")
    )
    task = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(BOUND):
            while not server.started:
                await asyncio.sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=BOUND) as http:
            yield http
    finally:
        server.should_exit = True
        async with asyncio.timeout(BOUND):
            await task


def bearer(user: str, role: str = "customer") -> dict[str, str]:
    return {"Authorization": f"Bearer {KEY.token(sub=user, **{ROLE_CLAIM: role})}"}


def parse(lines: Sequence[str]) -> list[Event]:
    found: list[Event] = []
    fields: dict[str, str] = {}
    for line in [*lines, ""]:
        if line == "":
            if fields:
                ident = fields.get("id")
                found.append(
                    Event(
                        fields["event"], json.loads(fields["data"]), int(ident) if ident else None
                    )
                )
            fields = {}
            continue
        name, _, value = line.partition(": ")
        fields[name] = value
    return found


async def post_message(
    http: httpx.AsyncClient, conversation: uuid.UUID, user: str, body: Any
) -> tuple[httpx.Response, list[Event], bytes]:
    async with http.stream(
        "POST", f"/conversations/{conversation}/messages", headers=bearer(user), json=body
    ) as response:
        raw = await response.aread()
    is_stream = response.headers.get("content-type", "").startswith("text/event-stream")
    return response, parse(raw.decode().splitlines()) if is_stream else [], raw


def stored(world: World, conversation: uuid.UUID) -> list[tuple[int, str, dict[str, Any]]]:
    return [(row.id, row.kind, row.payload) for row in world.conversation_events(conversation)]


async def test_a_reply_streams_status_then_the_stored_reply_then_done(
    world: World, async_runtime_engine: AsyncEngine
) -> None:
    conversation = world.add_conversation()
    async with serving(async_runtime_engine, ScriptedLLM([Turn(text="Happy to help.")])) as http:
        response, streamed, _ = await post_message(http, conversation, world.user, {"text": "Hi"})

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert [(e.kind, e.data) for e in streamed] == [
        ("status", {"state": "started"}),
        ("status", {"state": "thinking"}),
        ("reply", {"text": "Happy to help."}),
        ("done", {"stored": True}),
    ]
    (reply_id, kind, payload) = stored(world, conversation)[-1]
    assert (kind, payload) == ("reply", {"text": "Happy to help."})
    assert [e.id for e in streamed] == [None, None, reply_id, None]


async def test_text_written_alongside_a_tool_call_never_reaches_the_client(
    world: World, async_runtime_engine: AsyncEngine
) -> None:
    order = world.add_order(charged_minor=2_000)
    conversation = world.add_conversation()
    refund = {"order_id": order, "amount_minor": 2_000, "currency": "USD"}
    model = ScriptedLLM(
        [
            Turn(tool_calls=(tool_call("lookup_order", {"order_id": order}, "c1"),)),
            Turn(
                text="Your refund is on its way!",
                chunks=("Your refund ", "is on its way!"),
                tool_calls=(tool_call("propose_refund", refund, "c2"),),
            ),
        ]
    )
    async with serving(async_runtime_engine, model) as http:
        _, streamed, raw = await post_message(
            http, conversation, world.user, {"text": f"{order} arrived broken."}
        )

    assert b"on its way" not in raw
    assert [e.data["state"] for e in streamed if e.kind == "status"] == [
        "started",
        "thinking",
        "looking_up_order",
        "thinking",
        "checking_refund",
    ]
    outcome = [(e.id, e.kind, e.data) for e in streamed if e.id is not None]
    assert outcome == [
        (i, k, p) for i, k, p in stored(world, conversation) if k == "reply" and i == outcome[0][0]
    ]
    assert outcome[0][2] == {"template": "processing"}
    assert streamed[-1].kind == "done"


class Gated:
    """Holds the first model call until the test opens the gate."""

    def __init__(self, inner: ChatModel) -> None:
        self.inner = inner
        self.entered = asyncio.Event()
        self.gate = asyncio.Event()

    async def complete(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolSchema],
        *,
        deadline: float,
        purpose: Purpose,
        on_text: OnText | None = None,
    ) -> ModelResponse:
        self.entered.set()
        await self.gate.wait()
        return await self.inner.complete(
            messages, tools, deadline=deadline, purpose=purpose, on_text=on_text
        )


async def test_a_client_that_disconnects_mid_turn_does_not_stop_the_turn(
    world: World, async_runtime_engine: AsyncEngine
) -> None:
    conversation = world.add_conversation()
    model = Gated(ScriptedLLM([Turn(text="Done after all.")]))
    async with serving(async_runtime_engine, model) as http:
        async with http.stream(
            "POST",
            f"/conversations/{conversation}/messages",
            headers=bearer(world.user),
            json={"text": "Hi"},
        ) as response:
            assert response.status_code == 200
            async with asyncio.timeout(BOUND):
                await model.entered.wait()  # the turn is inside its model call
        # The client has gone; let the model answer.
        model.gate.set()
        async with asyncio.timeout(BOUND):
            while not any(
                k == "reply" for _, k, _ in await asyncio.to_thread(stored, world, conversation)
            ):
                await asyncio.sleep(0.05)

    replies = [p for _, k, p in stored(world, conversation) if k == "reply"]
    assert replies == [{"text": "Done after all."}]
    assert world.conversation(conversation).active_turn_id is None  # the lease was released


@pytest.fixture
def other(owner_engine: Engine) -> Iterator[World]:
    world = World(owner_engine)
    try:
        yield world
    finally:
        world.teardown()


async def test_a_missing_and_a_foreign_conversation_get_the_same_404(
    world: World, other: World, async_runtime_engine: AsyncEngine
) -> None:
    foreign = other.add_conversation()
    async with serving(async_runtime_engine, ScriptedLLM([])) as http:
        missing, _, missing_raw = await post_message(http, uuid.uuid4(), world.user, {"text": "Hi"})
        theirs, _, theirs_raw = await post_message(http, foreign, world.user, {"text": "Hi"})
    assert (missing.status_code, theirs.status_code) == (404, 404)
    assert missing_raw == theirs_raw == b'{"error":"not_found"}'
    assert stored(other, foreign) == []  # nothing written to their conversation


async def test_a_second_message_during_a_turn_gets_409_and_is_not_saved(
    world: World, async_runtime_engine: AsyncEngine, owner_engine: Engine
) -> None:
    conversation = world.add_conversation()
    with owner_engine.begin() as connection:
        connection.execute(
            update(conversations)
            .where(conversations.c.id == conversation)
            .values(active_turn_id=uuid.uuid4(), turn_expires_at=func.now() + timedelta(minutes=5))
        )
    async with serving(async_runtime_engine, ScriptedLLM([])) as http:
        response, _, raw = await post_message(http, conversation, world.user, {"text": "Hi"})
    assert response.status_code == 409
    assert raw == b'{"error":"reply_in_progress"}'
    assert stored(world, conversation) == []


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"text": ""}, "message_empty"),
        ({"text": "   "}, "message_empty"),
        ({"text": "x" * (SETTINGS.message_max_chars + 1)}, "message_too_long"),
        ({}, "invalid_request"),
        ({"text": 5}, "invalid_request"),
        ({"text": "Hi", "user": "someone_else"}, "invalid_request"),
    ],
)
async def test_an_invalid_message_gets_422_and_nothing_is_saved(
    world: World, async_runtime_engine: AsyncEngine, body: dict[str, Any], code: str
) -> None:
    conversation = world.add_conversation()
    async with serving(async_runtime_engine, ScriptedLLM([])) as http:
        response, _, raw = await post_message(http, conversation, world.user, body)
    assert response.status_code == 422
    assert json.loads(raw) == {"error": code}
    assert stored(world, conversation) == []


async def test_a_lock_timeout_at_the_start_gets_503_with_retry_after(
    world: World, async_runtime_engine: AsyncEngine
) -> None:
    conversation = world.add_conversation()
    settings = replace(SETTINGS, lock_timeout=timedelta(seconds=0.3))
    owner = create_async_engine(os.environ["AGENT_DB_OWNER_URL"])
    try:
        async with owner.connect() as holder, holder.begin():
            await holder.execute(
                select(conversations.c.id)
                .where(conversations.c.id == conversation)
                .with_for_update()
            )
            async with serving(async_runtime_engine, ScriptedLLM([]), settings) as http:
                response, _, raw = await post_message(
                    http, conversation, world.user, {"text": "Hi"}
                )
    finally:
        await owner.dispose()
    assert response.status_code == 503
    assert raw == b'{"error":"try_again"}'
    assert response.headers["retry-after"] == "1"
    assert stored(world, conversation) == []


async def test_a_message_past_a_limit_gets_429_with_retry_after_and_is_not_saved(
    world: World, async_runtime_engine: AsyncEngine, owner_engine: Engine
) -> None:
    conversation = world.add_conversation()
    with owner_engine.begin() as connection:
        connection.execute(
            insert(events).values(
                conversation_id=conversation,
                run_id=None,
                kind="customer_message",
                payload={"text": "hi", "c02": [], "c02_version": "c02-v1"},
                created_at=func.now(),
            )
        )
    before = stored(world, conversation)
    settings = replace(SETTINGS, messages_per_minute=1)
    async with serving(async_runtime_engine, ScriptedLLM([]), settings) as http:
        response, _, raw = await post_message(http, conversation, world.user, {"text": "Hi"})
    assert response.status_code == 429
    assert raw == b'{"error":"rate"}'
    assert response.headers["retry-after"] == "60"
    assert stored(world, conversation) == before  # the seeded message only; this one not added


async def test_only_an_existing_customer_may_post(
    world: World, async_runtime_engine: AsyncEngine
) -> None:
    conversation = world.add_conversation()
    async with serving(async_runtime_engine, ScriptedLLM([])) as http:
        reviewer, _, reviewer_raw = await http_post(http, conversation, world.user, "reviewer")
        stranger, _, stranger_raw = await http_post(
            http, conversation, f"user_unknown_{uuid.uuid4().hex[:8]}", "customer"
        )
    assert (reviewer.status_code, reviewer_raw) == (403, b'{"error":"wrong_role"}')
    assert (stranger.status_code, stranger_raw) == (403, b'{"error":"no_account"}')
    assert stored(world, conversation) == []


async def http_post(
    http: httpx.AsyncClient, conversation: uuid.UUID, user: str, role: str
) -> tuple[httpx.Response, None, bytes]:
    response = await http.post(
        f"/conversations/{conversation}/messages", headers=bearer(user, role), json={"text": "Hi"}
    )
    return response, None, response.content


async def test_the_stream_is_not_cached(world: World, async_runtime_engine: AsyncEngine) -> None:
    conversation = world.add_conversation()
    async with serving(async_runtime_engine, ScriptedLLM([Turn(text="Hi.")])) as http:
        response, _, _ = await post_message(http, conversation, world.user, {"text": "Hi"})
    assert response.headers["cache-control"] == "no-cache"


async def test_no_event_belongs_to_another_conversation(
    world: World, async_runtime_engine: AsyncEngine, owner_engine: Engine
) -> None:
    """The stored events streamed are this turn's run's, found after a snapshot taken before it
    started: another conversation's events written meanwhile never appear."""
    conversation = world.add_conversation()
    elsewhere = world.add_conversation()
    with owner_engine.begin() as connection:
        connection.execute(text("SELECT 1"))
        connection.execute(
            events.insert().values(conversation_id=elsewhere, kind="reply", payload={"text": "x"})
        )
    async with serving(async_runtime_engine, ScriptedLLM([Turn(text="Mine.")])) as http:
        _, streamed, _ = await post_message(http, conversation, world.user, {"text": "Hi"})
    assert [e.data for e in streamed if e.id is not None] == [{"text": "Mine."}]


async def test_a_try_again_reply_streams_without_its_internal_cause(
    world: World, async_runtime_engine: AsyncEngine
) -> None:
    """The stored reply says why (``cause``: the provider failed); the customer sees only the
    template (ADR-031's projection)."""
    conversation = world.add_conversation()
    model = ScriptedLLM([Turn(raises=ProviderUnavailable("the provider is down"))])
    async with serving(async_runtime_engine, model) as http:
        _, streamed, raw = await post_message(http, conversation, world.user, {"text": "Hi"})
    assert [(e.kind, e.data) for e in streamed if e.id is not None] == [
        ("reply", {"template": "try_again"})
    ]
    assert b"cause" not in raw
    assert any("cause" in p for _, k, p in stored(world, conversation) if k == "reply")
