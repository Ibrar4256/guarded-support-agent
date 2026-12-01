"""A reviewer's approve and decline (ADR-031 reviewer endpoints; ADR-003's compare-and-set,
ADR-009's A01-A03): the only writes that move a run out of ``AWAIT_APPROVAL`` by a human's hand.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from worker_world import World

from agent.core import escalations
from agent.core.lifecycle import RunStatus
from agent.db.proposal import APPROVE_STAGE, DECLINE_STAGE, reviewer_approve, reviewer_decline
from agent.db.schema import runs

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


async def test_a_reviewer_approves_a_pending_run(
    world: World, async_runtime_engine: AsyncEngine
) -> None:
    run = pending(world)

    async with async_runtime_engine.connect() as conn, conn.begin():
        ok = await reviewer_approve(
            conn, run, review_hash=HASH, review_revision=0, reviewer=REVIEWER, now=datetime.now(UTC)
        )

    assert ok is True
    after = world.row(run)
    assert after.status == RunStatus.APPROVED
    assert (after.approval_source, after.approved_by) == ("reviewer", REVIEWER)
    assert after.idempotency_key is not None and after.canonical_payload is not None
    (decision,) = [d for d in world.decisions(run) if d.stage == APPROVE_STAGE]
    assert (decision.outcome, decision.decided_by) == ("APPROVED", REVIEWER)


async def test_a_reviewer_declines_a_pending_run(
    world: World, async_runtime_engine: AsyncEngine
) -> None:
    run = pending(world)

    async with async_runtime_engine.connect() as conn, conn.begin():
        ok = await reviewer_decline(
            conn,
            run,
            review_revision=0,
            reviewer=REVIEWER,
            reason="customer's story doesn't match the order history",
            now=datetime.now(UTC),
        )

    assert ok is True
    after = world.row(run)
    assert after.status == RunStatus.ESCALATED
    assert after.escalation_reason == escalations.REVIEWER_DECLINED
    assert after.approved_by is None  # never touched
    (decision,) = [d for d in world.decisions(run) if d.stage == DECLINE_STAGE]
    assert decision.decided_by == REVIEWER
    assert "doesn't match" in decision.input_snapshot["reason"]
    # Unlike approve, nothing ever claims an ESCALATED run again (the worker only claims
    # APPROVED/EXECUTING), so the customer's own reply has to be written here, now, or never.
    (reply,) = [e for e in world.events(run) if e.kind == "reply"]
    assert reply.payload == {"template": "review_declined"}

    # The reviewer's own reason is never in that payload (ADR-009 non-disclosure): the customer
    # sees only the fixed template, not the audit-only text from the decision snapshot above.
    assert "doesn't match" not in str(reply.payload)


async def test_approve_refuses_the_wrong_hash(
    world: World, async_runtime_engine: AsyncEngine
) -> None:
    """A01: only approve's request carries a hash to bind to (decline's doesn't, by design)."""
    run = pending(world)

    async with async_runtime_engine.connect() as conn, conn.begin():
        ok = await reviewer_approve(
            conn,
            run,
            review_hash=HASH + "x",
            review_revision=0,
            reviewer=REVIEWER,
            now=datetime.now(UTC),
        )

    assert ok is False
    assert world.row(run).status == RunStatus.AWAIT_APPROVAL


async def act(
    conn: AsyncConnection, run_id: uuid.UUID, action: str, *, review_revision: int, reviewer: str
) -> bool:
    now = datetime.now(UTC)
    if action == "approve":
        return await reviewer_approve(
            conn,
            run_id,
            review_hash=HASH,
            review_revision=review_revision,
            reviewer=reviewer,
            now=now,
        )
    return await reviewer_decline(
        conn, run_id, review_revision=review_revision, reviewer=reviewer, reason="no", now=now
    )


@pytest.mark.parametrize("action", ["approve", "decline"])
async def test_a_stale_revision_changes_nothing(
    world: World, async_runtime_engine: AsyncEngine, action: str
) -> None:
    """A03: both actions bind to the revision the reviewer loaded."""
    run = pending(world)

    async with async_runtime_engine.connect() as conn, conn.begin():
        ok = await act(conn, run, action, review_revision=1, reviewer=REVIEWER)

    assert ok is False
    after = world.row(run)
    assert after.status == RunStatus.AWAIT_APPROVAL
    assert world.decisions(run) == []


@pytest.mark.parametrize("action", ["approve", "decline"])
async def test_the_runs_own_customer_cannot_act_as_its_reviewer(
    world: World, async_runtime_engine: AsyncEngine, action: str
) -> None:
    """A02: the compare-and-set itself refuses it before any write is attempted."""
    run = pending(world)

    async with async_runtime_engine.connect() as conn, conn.begin():
        ok = await act(conn, run, action, review_revision=0, reviewer=world.user)

    assert ok is False
    assert world.row(run).status == RunStatus.AWAIT_APPROVAL


@pytest.mark.parametrize("action", ["approve", "decline"])
async def test_an_expired_review_cannot_be_acted_on(
    world: World, async_runtime_engine: AsyncEngine, action: str
) -> None:
    run = pending(world, deadline=datetime.now(UTC) - timedelta(minutes=1))

    async with async_runtime_engine.connect() as conn, conn.begin():
        ok = await act(conn, run, action, review_revision=0, reviewer=REVIEWER)

    assert ok is False


async def test_a_run_no_longer_awaiting_approval_cannot_be_approved_twice(
    world: World, async_runtime_engine: AsyncEngine
) -> None:
    run = pending(world)
    async with async_runtime_engine.connect() as conn, conn.begin():
        first = await reviewer_approve(
            conn, run, review_hash=HASH, review_revision=0, reviewer=REVIEWER, now=datetime.now(UTC)
        )
        second = await reviewer_approve(
            conn, run, review_hash=HASH, review_revision=0, reviewer=REVIEWER, now=datetime.now(UTC)
        )

    assert (first, second) == (True, False)


def test_the_database_itself_refuses_a_self_approval(world: World, owner_engine: Engine) -> None:
    """Defense in depth below the application check (ADR-009's own CHECK constraint)."""
    run = pending(world)
    with (
        pytest.raises(IntegrityError, match="no_self_approval"),
        owner_engine.begin() as connection,
    ):
        connection.execute(runs.update().where(runs.c.id == run).values(approved_by=world.user))
