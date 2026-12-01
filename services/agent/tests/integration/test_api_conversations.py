"""The chat API's first slice (ADR-031): identity from a verified token, conversations created and
listed by their owner only, and refusals that say no more than they must."""

import time
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import timedelta

import httpx
import pytest
from agent_testing.fakes import RecordingAlerter
from agent_testing.scripted_llm import ScriptedLLM
from agent_testing.tokens import AZP, ROLE_CLAIM, SigningKey
from sqlalchemy import Engine, delete, func, select
from sqlalchemy.ext.asyncio import AsyncEngine
from test_api_messages import STREAM
from turn_helpers import turn_deps
from worker_world import World

from agent.api.app import create_app
from agent.api.auth import StaticKeys, TokenVerifier
from agent.db.schema import conversations, customers

KEY = SigningKey("kid-api")
VERIFIER = TokenVerifier(
    StaticKeys(KEY.jwks()),
    allowed_azp=frozenset({AZP}),
    role_claim=ROLE_CLAIM,
    leeway=timedelta(seconds=5),
)


@pytest.fixture
async def client(async_runtime_engine: AsyncEngine) -> AsyncIterator[httpx.AsyncClient]:
    deps = turn_deps(async_runtime_engine, ScriptedLLM([]), alerter=RecordingAlerter(), records=[])
    app = create_app(
        engine=async_runtime_engine,
        verifier=VERIFIER,
        turn_deps=deps,
        stream=STREAM,
        allowed_origins=frozenset({AZP}),
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as http:
        yield http


@pytest.fixture
def other(owner_engine: Engine) -> Iterator[World]:
    """A second customer, with their own conversation."""
    world = World(owner_engine)
    try:
        yield world
    finally:
        world.teardown()


def bearer(user: str, role: str = "customer") -> dict[str, str]:
    return {"Authorization": f"Bearer {KEY.token(sub=user, **{ROLE_CLAIM: role})}"}


async def test_a_customer_creates_conversations_and_lists_only_their_own(
    client: httpx.AsyncClient, world: World, other: World
) -> None:
    foreign = other.add_conversation()

    created = await client.post("/conversations", headers=bearer(world.user))
    assert created.status_code == 201
    conversation = uuid.UUID(created.json()["id"])
    assert world.conversation(conversation).user_id == world.user

    listed = await client.get("/conversations", headers=bearer(world.user))
    assert listed.status_code == 200
    ids = [item["id"] for item in listed.json()["conversations"]]
    assert ids == [str(conversation)]
    assert str(foreign) not in ids


async def test_a_conversation_with_nothing_stored_yet_has_no_preview(
    client: httpx.AsyncClient, world: World
) -> None:
    conversation = world.add_conversation()

    listed = await client.get("/conversations", headers=bearer(world.user))

    item = next(i for i in listed.json()["conversations"] if i["id"] == str(conversation))
    assert item["preview"] is None


async def test_the_list_previews_each_conversations_latest_event(
    client: httpx.AsyncClient, world: World
) -> None:
    older = world.add_conversation()
    world.add_event(older, "customer_message", {"text": "hello"})

    newer = world.add_conversation()
    world.add_event(newer, "customer_message", {"text": "first"})
    world.add_event(newer, "reply", {"text": "how can I help?"})

    listed = await client.get("/conversations", headers=bearer(world.user))
    by_id = {item["id"]: item for item in listed.json()["conversations"]}

    assert by_id[str(older)]["preview"] == {"kind": "customer_message", "text": "hello"}
    assert by_id[str(newer)]["preview"] == {"kind": "reply", "text": "how can I help?"}


async def test_the_preview_is_never_a_kind_the_customer_may_not_see(
    client: httpx.AsyncClient, world: World
) -> None:
    conversation = world.add_conversation()
    world.add_event(conversation, "customer_message", {"text": "ok"})
    # A kind customer_view has no case for at all (not just one with a missing field): never
    # sent as a preview either, same as it's never sent on either live stream.
    world.add_event(conversation, "internal_only_kind", {"secret": "nope"})

    listed = await client.get("/conversations", headers=bearer(world.user))

    item = next(i for i in listed.json()["conversations"] if i["id"] == str(conversation))
    assert item["preview"] is None


def count_conversations(owner_engine: Engine, user: str) -> int:
    with owner_engine.connect() as connection:
        query = select(func.count()).where(conversations.c.user_id == user)
        return int(connection.execute(query).scalar_one())


async def test_a_verified_user_without_a_customer_record_is_forbidden_and_nothing_is_written(
    client: httpx.AsyncClient, owner_engine: Engine
) -> None:
    stranger = f"user_unknown_{uuid.uuid4().hex[:8]}"
    try:
        for request in (client.post, client.get):
            response = await request("/conversations", headers=bearer(stranger))
            assert response.status_code == 403
            assert response.json() == {"error": "no_account"}
        with owner_engine.connect() as connection:
            known = connection.execute(select(customers.c.id).where(customers.c.id == stranger))
            assert known.first() is None
        assert count_conversations(owner_engine, stranger) == 0
    finally:  # only if the code under test wrongly created them
        with owner_engine.begin() as connection:
            connection.execute(delete(conversations).where(conversations.c.user_id == stranger))
            connection.execute(delete(customers).where(customers.c.id == stranger))


async def test_a_reviewer_token_is_not_a_customer(
    client: httpx.AsyncClient, world: World, owner_engine: Engine
) -> None:
    for request in (client.post, client.get):
        response = await request("/conversations", headers=bearer(world.user, role="reviewer"))
        assert response.status_code == 403
        assert response.json() == {"error": "wrong_role"}
    assert count_conversations(owner_engine, world.user) == 0


async def test_every_unauthenticated_request_gets_the_same_401(
    client: httpx.AsyncClient, world: World, owner_engine: Engine
) -> None:
    valid = KEY.token(sub=world.user)
    expired = KEY.token(sub=world.user, exp=int(time.time()) - 60)
    attempts = [
        client.post("/conversations"),
        client.post("/conversations", headers={"Authorization": f"Bearer {expired}"}),
        client.post("/conversations", headers={"Authorization": "Basic dXNlcjpwYXNz"}),
        client.post("/conversations", params={"token": valid}),  # never read from the URL
        client.get("/conversations", params={"access_token": valid}),
    ]
    responses = [await attempt for attempt in attempts]
    assert {r.status_code for r in responses} == {401}
    assert {r.content for r in responses} == {b'{"error":"unauthorized"}'}
    assert {r.headers.get("www-authenticate") for r in responses} == {"Bearer"}
    assert count_conversations(owner_engine, world.user) == 0


async def test_the_api_publishes_no_docs_or_spec(client: httpx.AsyncClient) -> None:
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert (await client.get(path)).status_code == 404


# --- CORS: the allowed frontend origin can call this cross-origin (web's own 405 found in
# testing, not by any test, before this) -------------------------------------------------------


async def test_a_preflight_from_the_allowed_origin_is_let_through(
    client: httpx.AsyncClient,
) -> None:
    response = await client.options(
        "/conversations",
        headers={
            "Origin": AZP,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type",
        },
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == AZP
    assert "POST" in response.headers["access-control-allow-methods"]


async def test_a_real_response_exposes_retry_after_to_the_allowed_origin(
    client: httpx.AsyncClient, world: World
) -> None:
    response = await client.post("/conversations", headers={**bearer(world.user), "Origin": AZP})

    assert response.status_code == 201
    assert response.headers["access-control-allow-origin"] == AZP
    assert "retry-after" in response.headers["access-control-expose-headers"].lower()


async def test_a_disallowed_origin_gets_no_cors_headers(client: httpx.AsyncClient) -> None:
    response = await client.options(
        "/conversations",
        headers={
            "Origin": "https://not-our-frontend.example",
            "Access-Control-Request-Method": "POST",
        },
    )

    assert "access-control-allow-origin" not in response.headers
