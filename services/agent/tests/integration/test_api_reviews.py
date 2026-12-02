"""The reviewer endpoints (ADR-031): GET /reviews, GET /reviews/{run_id}, POST approve/decline.
Reviewer role only; no ``customers`` row needed. A real uvicorn (see test_api_messages for why).
"""

import uuid
from datetime import UTC, datetime, timedelta

from agent_testing.scripted_llm import ScriptedLLM
from sqlalchemy.ext.asyncio import AsyncEngine
from test_api_messages import bearer, serving
from worker_world import World

from agent.core.lifecycle import RunStatus

HASH = "a" * 64
REVIEWER = "reviewer_bob"


def pending(
    world: World, *, hash_: str = HASH, revision: int = 0, deadline: datetime | None = None
) -> uuid.UUID:
    return world.add_refund_run(
        world.add_order(),
        2_000,
        RunStatus.AWAIT_APPROVAL,
        review_hash=hash_,
        review_revision=revision,
        review_deadline=deadline or datetime.now(UTC) + timedelta(hours=1),
    )


async def test_the_queue_lists_pending_reviews(
    world: World, async_runtime_engine: AsyncEngine
) -> None:
    run = pending(world)

    async with serving(async_runtime_engine, ScriptedLLM([])) as http:
        response = await http.get("/reviews", headers=bearer(REVIEWER, role="reviewer"))

    assert response.status_code == 200
    ids = [item["run_id"] for item in response.json()["reviews"]]
    assert str(run) in ids


async def test_a_customer_token_cannot_see_the_queue(
    world: World, async_runtime_engine: AsyncEngine
) -> None:
    async with serving(async_runtime_engine, ScriptedLLM([])) as http:
        response = await http.get("/reviews", headers=bearer(world.user, role="customer"))

    assert response.status_code == 403


async def test_review_detail_has_the_proposal_and_messages(
    world: World, async_runtime_engine: AsyncEngine
) -> None:
    run = pending(world)

    async with serving(async_runtime_engine, ScriptedLLM([])) as http:
        response = await http.get(f"/reviews/{run}", headers=bearer(REVIEWER, role="reviewer"))

    assert response.status_code == 200
    body = response.json()
    assert (body["review_hash"], body["review_revision"]) == (HASH, 0)
    assert body["amount_minor"] == 2_000


async def test_a_missing_and_a_decided_review_get_the_same_404(
    world: World, async_runtime_engine: AsyncEngine
) -> None:
    decided = world.add_refund_run(world.add_order(), 2_000, RunStatus.APPROVED)

    async with serving(async_runtime_engine, ScriptedLLM([])) as http:
        missing = await http.get(
            f"/reviews/{uuid.uuid4()}", headers=bearer(REVIEWER, role="reviewer")
        )
        theirs = await http.get(f"/reviews/{decided}", headers=bearer(REVIEWER, role="reviewer"))

    assert (missing.status_code, theirs.status_code) == (404, 404)
    assert missing.content == theirs.content == b'{"error":"not_found"}'


async def test_a_reviewer_approves_a_pending_run(
    world: World, async_runtime_engine: AsyncEngine
) -> None:
    run = pending(world)

    async with serving(async_runtime_engine, ScriptedLLM([])) as http:
        response = await http.post(
            f"/reviews/{run}/approve",
            json={"review_hash": HASH, "review_revision": 0},
            headers=bearer(REVIEWER, role="reviewer"),
        )

    assert response.status_code == 200
    assert world.row(run).status == RunStatus.APPROVED


async def test_a_stale_approval_gets_409_and_changes_nothing(
    world: World, async_runtime_engine: AsyncEngine
) -> None:
    run = pending(world)

    async with serving(async_runtime_engine, ScriptedLLM([])) as http:
        response = await http.post(
            f"/reviews/{run}/approve",
            json={"review_hash": HASH, "review_revision": 1},  # stale
            headers=bearer(REVIEWER, role="reviewer"),
        )

    assert response.status_code == 409
    assert response.json() == {"error": "stale_review"}
    assert world.row(run).status == RunStatus.AWAIT_APPROVAL


async def test_approving_a_missing_review_gets_404_not_409(
    world: World, async_runtime_engine: AsyncEngine
) -> None:
    async with serving(async_runtime_engine, ScriptedLLM([])) as http:
        response = await http.post(
            f"/reviews/{uuid.uuid4()}/approve",
            json={"review_hash": HASH, "review_revision": 0},
            headers=bearer(REVIEWER, role="reviewer"),
        )

    assert response.status_code == 404


async def test_a_reviewer_declines_a_pending_run(
    world: World, async_runtime_engine: AsyncEngine
) -> None:
    run = pending(world)

    async with serving(async_runtime_engine, ScriptedLLM([])) as http:
        response = await http.post(
            f"/reviews/{run}/decline",
            json={"reason": "doesn't match the order", "review_revision": 0},
            headers=bearer(REVIEWER, role="reviewer"),
        )

    assert response.status_code == 200
    assert world.row(run).status == RunStatus.ESCALATED
    (reply,) = [e for e in world.events(run) if e.kind == "reply"]
    assert reply.payload == {"template": "review_declined"}


async def test_a_customer_token_cannot_approve_or_decline(
    world: World, async_runtime_engine: AsyncEngine
) -> None:
    run = pending(world)

    async with serving(async_runtime_engine, ScriptedLLM([])) as http:
        approve = await http.post(
            f"/reviews/{run}/approve",
            json={"review_hash": HASH, "review_revision": 0},
            headers=bearer(world.user, role="customer"),
        )
        decline = await http.post(
            f"/reviews/{run}/decline",
            json={"reason": "no", "review_revision": 0},
            headers=bearer(world.user, role="customer"),
        )

    assert (approve.status_code, decline.status_code) == (403, 403)
    assert world.row(run).status == RunStatus.AWAIT_APPROVAL


async def test_a_reviewer_needs_no_customers_row(async_runtime_engine: AsyncEngine) -> None:
    """Unlike the customer endpoints, reviewer role alone is enough (ADR-031)."""
    async with serving(async_runtime_engine, ScriptedLLM([])) as http:
        response = await http.get(
            "/reviews", headers=bearer("reviewer_with_no_customer_row", role="reviewer")
        )

    assert response.status_code == 200
