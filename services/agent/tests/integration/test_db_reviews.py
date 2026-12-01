"""What a reviewer sees (ADR-031): the queue, and one review's detail with its rule ids, C02
pattern ids and warrant status, never the model's free text.
"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import insert
from worker_world import World

from agent.core.lifecycle import RunStatus
from agent.core.policy import POLICY_VERSION
from agent.db import reviews
from agent.db.proposal import PROPOSAL_STAGE
from agent.db.schema import decisions, events
from agent.db.turns import CUSTOMER_MESSAGE


def add_message(world: World, conversation: uuid.UUID, text: str, c02: list[str]) -> None:
    with world.transaction() as connection:
        connection.execute(
            insert(events).values(
                conversation_id=conversation,
                run_id=None,
                kind=CUSTOMER_MESSAGE,
                payload={"text": text, "c02": c02, "c02_version": "c02-v1"},
            )
        )


def add_proposal_decision(
    world: World, run: uuid.UUID, *, rule_ids: list[str], warrant_status: str | None
) -> None:
    input_snapshot: dict[str, Any] = {}
    if warrant_status is not None:
        input_snapshot["warrant"] = {"status": warrant_status}
    with world.transaction() as connection:
        connection.execute(
            insert(decisions).values(
                run_id=run,
                action_id=f"act_{uuid.uuid4().hex[:12]}",
                stage=PROPOSAL_STAGE,
                outcome="REVIEW",
                rule_ids=rule_ids,
                policy_version=POLICY_VERSION,
                config_snapshot={},
                input_snapshot=input_snapshot,
                decided_by="policy",
            )
        )


async def test_the_queue_lists_only_pending_reviews_by_deadline(
    world: World, async_runtime_engine: Any
) -> None:
    soon = world.add_refund_run(
        world.add_order(),
        2_000,
        RunStatus.AWAIT_APPROVAL,
        review_deadline=datetime.now(UTC) + timedelta(hours=1),
    )
    later = world.add_refund_run(
        world.add_order(),
        3_000,
        RunStatus.AWAIT_APPROVAL,
        review_deadline=datetime.now(UTC) + timedelta(hours=2),
    )
    world.add_refund_run(world.add_order(), 1_000, RunStatus.APPROVED)  # not pending

    async with async_runtime_engine.connect() as conn:
        queue = await reviews.list_pending_reviews(conn)

    ours = [r for r in queue if r.run_id in (soon, later)]
    assert [r.run_id for r in ours] == [soon, later]  # earliest deadline first


async def test_review_detail_has_the_proposal_messages_rules_and_warrant_status(
    world: World, async_runtime_engine: Any
) -> None:
    run = world.add_refund_run(
        world.add_order(),
        2_000,
        RunStatus.AWAIT_APPROVAL,
        review_hash="h" * 64,
        review_revision=2,
        review_deadline=datetime.now(UTC) + timedelta(hours=1),
    )
    conversation = world.row(run).conversation_id
    add_message(world, conversation, "my order never arrived", [])
    add_message(world, conversation, "please hurry", ["C02_AUTHORITY_CLAIM"])
    add_proposal_decision(world, run, rule_ids=["R07_ABOVE_LIMIT"], warrant_status="not_warranted")

    async with async_runtime_engine.connect() as conn:
        detail = await reviews.review_detail(conn, run)

    assert detail is not None
    assert (detail.review_hash, detail.review_revision) == ("h" * 64, 2)
    assert detail.rule_ids == ("R07_ABOVE_LIMIT",)
    assert detail.c02_pattern_ids == ("C02_AUTHORITY_CLAIM",)
    assert detail.warrant_status == "not_warranted"
    assert detail.customer_messages == ("my order never arrived", "please hurry")


async def test_review_detail_is_none_for_a_run_not_awaiting_approval(
    world: World, async_runtime_engine: Any
) -> None:
    run = world.add_refund_run(world.add_order(), 2_000, RunStatus.APPROVED)

    async with async_runtime_engine.connect() as conn:
        detail = await reviews.review_detail(conn, run)

    assert detail is None


async def test_review_detail_is_none_for_a_missing_run(async_runtime_engine: Any) -> None:
    async with async_runtime_engine.connect() as conn:
        detail = await reviews.review_detail(conn, uuid.uuid4())

    assert detail is None


async def test_review_detail_without_a_proposal_decision_has_empty_rules_and_no_warrant(
    world: World, async_runtime_engine: Any
) -> None:
    run = world.add_refund_run(
        world.add_order(),
        2_000,
        RunStatus.AWAIT_APPROVAL,
        review_deadline=datetime.now(UTC) + timedelta(hours=1),
    )

    async with async_runtime_engine.connect() as conn:
        detail = await reviews.review_detail(conn, run)

    assert detail is not None
    assert detail.rule_ids == ()
    assert detail.warrant_status is None
