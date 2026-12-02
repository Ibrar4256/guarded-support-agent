"""Resolving escalations (ADR-034, building ADR-009's resolve action): the open-escalations
queue, the resolve itself, and its endpoints. The safety effect (R18 releases the customer) is
asserted through a real turn in test_turn_proposal.
"""

import uuid
from datetime import UTC, datetime

from agent_testing.scripted_llm import ScriptedLLM
from sqlalchemy.ext.asyncio import AsyncEngine
from test_api_messages import bearer, serving
from worker_world import World

from agent.core.lifecycle import RunStatus
from agent.db.escalation_queue import (
    RESOLUTION_STAGE,
    RESOLVED,
    list_open_escalations,
    resolve_escalation,
)

REVIEWER = "reviewer_bob"
NOTE = "called the customer; replacement sent out of band"


async def open_ids(engine: AsyncEngine) -> set[uuid.UUID]:
    async with engine.connect() as conn:
        return {item.run_id for item in await list_open_escalations(conn)}


async def resolve(engine: AsyncEngine, run: uuid.UUID) -> bool:
    async with engine.begin() as conn:
        return await resolve_escalation(
            conn, run, reviewer=REVIEWER, note=NOTE, now=datetime.now(UTC)
        )


async def test_the_queue_holds_exactly_the_unresolved_runs_nobody_is_working_on(
    world: World, async_runtime_engine: AsyncEngine
) -> None:
    escalated = world.add_run(RunStatus.ESCALATED)
    flagged_completed = world.add_run(RunStatus.COMPLETED, c01_flagged_at=datetime.now(UTC))
    resolved = world.add_run(
        RunStatus.ESCALATED,
        escalation_resolved_at=datetime.now(UTC),
        escalation_resolved_by=REVIEWER,
    )
    flagged_in_review = world.add_run(RunStatus.AWAIT_APPROVAL, c01_flagged_at=datetime.now(UTC))
    reconciling = world.add_run(RunStatus.NEEDS_RECONCILIATION)  # escalated_at set, money moving
    plain = world.add_run(RunStatus.COMPLETED)

    found = await open_ids(async_runtime_engine)

    assert {escalated, flagged_completed} <= found
    assert not {resolved, flagged_in_review, reconciling, plain} & found


async def test_resolving_sets_who_and_when_and_logs_the_note_once(
    world: World, async_runtime_engine: AsyncEngine
) -> None:
    run = world.add_run(RunStatus.ESCALATED)  # never proposed: no action_id

    assert await resolve(async_runtime_engine, run)
    again = await resolve(async_runtime_engine, run)

    row = world.row(run)
    assert row.escalation_resolved_at is not None and row.escalation_resolved_by == REVIEWER
    assert row.status == RunStatus.ESCALATED  # bookkeeping only: no transition
    (decision,) = world.decisions(run)
    assert (decision.stage, decision.outcome, decision.decided_by) == (
        RESOLUTION_STAGE,
        RESOLVED,
        REVIEWER,
    )
    assert decision.input_snapshot == {"note": NOTE} and decision.action_id is None
    assert again is False
    assert run not in await open_ids(async_runtime_engine)


async def test_a_run_in_flight_or_never_escalated_or_missing_cannot_be_resolved(
    world: World, async_runtime_engine: AsyncEngine
) -> None:
    in_review = world.add_run(RunStatus.AWAIT_APPROVAL, c01_flagged_at=datetime.now(UTC))
    reconciling = world.add_run(RunStatus.NEEDS_RECONCILIATION)
    plain = world.add_run(RunStatus.COMPLETED)

    for run in (in_review, reconciling, plain, uuid.uuid4()):
        assert await resolve(async_runtime_engine, run) is False

    for run in (in_review, reconciling, plain):
        assert world.row(run).escalation_resolved_at is None
        assert world.decisions(run) == []


# --- the endpoints ------------------------------------------------------------------------------


async def test_a_reviewer_lists_and_resolves_and_a_second_resolve_is_a_404(
    world: World, async_runtime_engine: AsyncEngine
) -> None:
    run = world.add_run(RunStatus.ESCALATED)
    headers = bearer(REVIEWER, role="reviewer")

    async with serving(async_runtime_engine, ScriptedLLM([])) as http:
        listed = await http.get("/escalations", headers=headers)
        first = await http.post(f"/escalations/{run}/resolve", json={"note": NOTE}, headers=headers)
        second = await http.post(
            f"/escalations/{run}/resolve", json={"note": NOTE}, headers=headers
        )
        missing = await http.post(
            f"/escalations/{uuid.uuid4()}/resolve", json={"note": NOTE}, headers=headers
        )

    assert listed.status_code == 200
    (item,) = [i for i in listed.json()["escalations"] if i["run_id"] == str(run)]
    assert (item["status"], item["reason"], item["customer"]) == (
        "ESCALATED",
        "unrecorded",
        world.user,
    )
    assert (first.status_code, first.json()) == (200, {"status": "resolved"})
    assert (second.status_code, missing.status_code) == (404, 404)
    assert second.content == missing.content == b'{"error":"not_found"}'
    assert world.row(run).escalation_resolved_by == REVIEWER


async def test_a_resolve_needs_a_note(world: World, async_runtime_engine: AsyncEngine) -> None:
    run = world.add_run(RunStatus.ESCALATED)
    headers = bearer(REVIEWER, role="reviewer")

    async with serving(async_runtime_engine, ScriptedLLM([])) as http:
        empty = await http.post(f"/escalations/{run}/resolve", json={"note": ""}, headers=headers)
        absent = await http.post(f"/escalations/{run}/resolve", json={}, headers=headers)

    assert (empty.status_code, absent.status_code) == (422, 422)
    assert world.row(run).escalation_resolved_at is None


async def test_a_customer_token_can_neither_list_nor_resolve(
    world: World, async_runtime_engine: AsyncEngine
) -> None:
    run = world.add_run(RunStatus.ESCALATED)
    headers = bearer(world.user, role="customer")

    async with serving(async_runtime_engine, ScriptedLLM([])) as http:
        listed = await http.get("/escalations", headers=headers)
        resolved = await http.post(
            f"/escalations/{run}/resolve", json={"note": NOTE}, headers=headers
        )

    assert (listed.status_code, resolved.status_code) == (403, 403)
    assert world.row(run).escalation_resolved_at is None
