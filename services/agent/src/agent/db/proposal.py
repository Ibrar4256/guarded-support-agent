"""Database side of the proposal path (ADR-009 proposal phase, Concurrency, Decision log;
ADR-004 step 1; ADR-008 transitions out of ``AGENT_STEP``).

Nothing here commits on its own; the turn owns its transactions. Lock order (ADR-009):
``customers`` → ``conversations`` → ``runs`` → ``policy_controls``. Every read that feeds a
per-customer rule (R05, R06, R11, R12, R16, R17, R18) runs **inside** the customer-locked
transaction: read before the lock, two concurrent proposals would each miss the other. What runs
before the lock is only what needs no database: parsing, validation and the ``action_id``.
"""

import secrets
import uuid
from dataclasses import asdict
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import exists, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from agent.core import escalations
from agent.core.capacity import (
    ApprovalSource,
    is_live_policy_approved,
    policy_approved_in_window,
    used_by_customer,
    used_on_order,
)
from agent.core.lifecycle import RunStatus, require_transition
from agent.core.policy import (
    POLICY_VERSION,
    InjectionSignals,
    PolicyConfig,
    ProposalInputs,
    RefundProposal,
    ReviewDecline,
    RuleId,
    WarrantVerdict,
)
from agent.core.replies import ReplyTemplate
from agent.db.clock import stamped
from agent.db.presend import (
    CONTROLS_ROW_ID,
    DECIDED_BY_POLICY,
    db_now,
    jsonable,
    load_controls,
    load_history,
    load_lookups,
    load_order,
    record_of,
)
from agent.db.schema import decisions, events, policy_controls, runs
from agent.db.turns import CUSTOMER_MESSAGE, REPLY, append_event
from agent.refund_client.payload import canonical_payload

PROPOSAL_STAGE = "proposal"
BREAKER_TRIP_STAGE = "breaker_trip"
APPROVE_STAGE = "reviewer_approve"
DECLINE_STAGE = "reviewer_decline"
PENDING_REVIEW = "pending_review"
# R17 counts "proposals in the last 24 h": one ``proposal`` decision row per proposal.
PROPOSAL_DAY = timedelta(hours=24)
IDEMPOTENCY_KEY_BYTES = 32


def new_action_id() -> str:
    """ADR-009: assigned when a proposal is validated. Fits refund-api's id pattern."""
    return f"act_{uuid.uuid4().hex}"


def approval_values(proposal: RefundProposal) -> dict[str, Any]:
    """What approval writes to the run (ADR-004 step 1): the proposal, a fresh idempotency key
    and the canonical payload, in the approving transaction, before any call. The e2e helper
    ``make_approved_run`` uses this too, so a test-made run has the same shape as a real one."""
    return {
        "action_id": proposal.action_id,
        "order_id": proposal.order_id,
        "amount_minor": proposal.amount_minor,
        "currency": proposal.currency,
        "idempotency_key": secrets.token_urlsafe(IDEMPOTENCY_KEY_BYTES),
        "canonical_payload": canonical_payload(
            order_id=proposal.order_id,
            amount_minor=proposal.amount_minor,
            currency=proposal.currency,
            action_id=proposal.action_id,
        ),
    }


async def load_proposal_inputs(
    conn: AsyncConnection,
    *,
    run_id: uuid.UUID,
    user: str,
    proposal: RefundProposal,
    breaker_window: timedelta,
    signal_window: timedelta,
    warrant: WarrantVerdict,
    at: datetime | None,
) -> ProposalInputs:
    """Database reads only, under the customer lock. Raises ``MissingInputError`` (fail closed).
    The policy's "now" is ``at`` when the clock gives one (ADR-026), else the database's."""
    now = at if at is not None else await db_now(conn)
    return ProposalInputs(
        proposal=proposal,
        session_user_id=user,
        order=await load_order(conn, proposal.order_id),
        looked_up_order_ids=await load_lookups(conn, run_id),
        history=await load_history(conn, user, proposal.order_id),
        declines=await _declines_on_order(conn, proposal.order_id),
        has_unresolved_escalation=await _has_unresolved_escalation(conn, user),
        customer_pending_reviews=await _count_reviews(conn, user),
        customer_proposals_last_24h=await _count_recent_proposals(conn, user, now),
        global_policy_approved_in_breaker_window_minor=await _global_policy_approved(
            conn, now, breaker_window
        ),
        global_pending_reviews=await _count_reviews(conn, None),
        controls=await load_controls(conn),
        injection_signals=await load_injection_signals(conn, run_id, now, signal_window),
        warrant=warrant,
        now=now,
    )


async def load_injection_signals(
    conn: AsyncConnection, run_id: uuid.UUID, now: datetime, window: timedelta
) -> InjectionSignals:
    """C02 (ADR-029 S1): the ids stored with this conversation's customer messages from the last
    ``window``, measured from the policy's ``now`` so the eval clock applies. Messages stored
    before C02 have no ids and count as unmatched."""
    conversation = select(runs.c.conversation_id).where(runs.c.id == run_id).scalar_subquery()
    rows = await conn.execute(
        select(events.c.payload["c02"], events.c.payload["c02_version"]).where(
            events.c.conversation_id == conversation,
            events.c.kind == CUSTOMER_MESSAGE,
            events.c.created_at >= now - window,
        )
    )
    pattern_ids: set[str] = set()
    versions: set[str] = set()
    for ids, version in rows:
        if ids:
            pattern_ids.update(ids)
            versions.add(version)
    return InjectionSignals(tuple(sorted(pattern_ids)), tuple(sorted(versions)))


async def _declines_on_order(conn: AsyncConnection, order_id: str) -> list[ReviewDecline]:
    """R18: reviewer declines of any action on this order (the decision log is the record)."""
    rows = await conn.execute(
        select(decisions.c.decided_at)
        .join(runs, runs.c.id == decisions.c.run_id)
        .where(decisions.c.stage == DECLINE_STAGE, runs.c.order_id == order_id)
    )
    return [ReviewDecline(order_id, declined_at) for declined_at in rows.scalars()]


async def _has_unresolved_escalation(conn: AsyncConnection, user: str) -> bool:
    """R18: a run that is ``ESCALATED`` or C01-flagged and not yet resolved. ``escalated_at``
    alone doesn't count: a reconciliation alert on a confirmed refund isn't an escalation."""
    query = select(
        exists().where(
            runs.c.user_id == user,
            (runs.c.status == RunStatus.ESCALATED) | runs.c.c01_flagged_at.is_not(None),
            runs.c.escalation_resolved_at.is_(None),
        )
    )
    return bool((await conn.execute(query)).scalar_one())


async def _count_reviews(conn: AsyncConnection, user: str | None) -> int:
    """R16 (one customer) and R19 (``user=None``: system-wide): runs waiting for a reviewer."""
    query = select(func.count()).where(runs.c.status == RunStatus.AWAIT_APPROVAL)
    if user is not None:
        query = query.where(runs.c.user_id == user)
    return int((await conn.execute(query)).scalar_one())


async def _count_recent_proposals(conn: AsyncConnection, user: str, now: datetime) -> int:
    query = (
        select(func.count())
        .select_from(decisions.join(runs, runs.c.id == decisions.c.run_id))
        .where(
            runs.c.user_id == user,
            decisions.c.stage == PROPOSAL_STAGE,
            decisions.c.decided_at > now - PROPOSAL_DAY,
        )
    )
    return int((await conn.execute(query)).scalar_one())


async def _global_policy_approved(
    conn: AsyncConnection, now: datetime, breaker_window: timedelta
) -> int:
    """R13: live policy-approved amount system-wide with ``approved_at`` in the breaker window.
    The rows are filtered by the core's own definition, so SQL and policy can't disagree."""
    rows = await conn.execute(
        select(runs).where(
            runs.c.approval_source == ApprovalSource.POLICY,
            runs.c.approved_at >= now - breaker_window,
            runs.c.action_id.is_not(None),
            runs.c.amount_minor.is_not(None),
        )
    )
    return sum(r.amount_minor for r in rows if is_live_policy_approved(record_of(r)))


def snapshots(
    inputs: ProposalInputs, config: PolicyConfig
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The decision row's config and input snapshots (ADR-009): the order facts and the totals
    the rules saw, so the decision can be replayed."""
    proposal, now = inputs.proposal, inputs.now
    excluded = proposal.action_id
    input_snapshot = {
        "proposal": asdict(proposal),
        "order": asdict(inputs.order),
        "looked_up_order_ids": sorted(inputs.looked_up_order_ids),
        "used_on_order_minor": used_on_order(
            inputs.history,
            order_id=proposal.order_id,
            exclude_action_id=excluded,
            include_pending=True,
        ),
        "used_by_customer_minor": used_by_customer(
            inputs.history,
            exclude_action_id=excluded,
            now=now,
            window=config.per_customer_window,
            include_pending=True,
        ),
        "policy_approved_in_window_minor": policy_approved_in_window(
            inputs.history, exclude_action_id=excluded, now=now, window=config.per_customer_window
        ),
        "declines_on_order": len(inputs.declines),
        "has_unresolved_escalation": inputs.has_unresolved_escalation,
        "customer_pending_reviews": inputs.customer_pending_reviews,
        "customer_proposals_last_24h": inputs.customer_proposals_last_24h,
        "global_policy_approved_in_breaker_window_minor": (
            inputs.global_policy_approved_in_breaker_window_minor
        ),
        "global_pending_reviews": inputs.global_pending_reviews,
        "controls": asdict(inputs.controls),
        "injection_signals": asdict(inputs.injection_signals),
        "warrant": asdict(inputs.warrant),  # status, problem, the proposal it judged, model
        "now": now,
    }
    return jsonable(asdict(config)), jsonable(input_snapshot)


async def insert_decision(
    conn: AsyncConnection,
    *,
    run_id: uuid.UUID,
    action_id: str | None,  # None: an escalation resolved before any proposal (ADR-034)
    stage: str,
    outcome: str,
    rule_ids: tuple[str, ...],
    policy_version: str,
    config_snapshot: dict[str, Any],
    input_snapshot: dict[str, Any],
    review_hash: str | None,
    at: datetime | None,
    decided_by: str = DECIDED_BY_POLICY,
) -> None:
    await conn.execute(
        insert(decisions).values(
            run_id=run_id,
            action_id=action_id,
            stage=stage,
            outcome=outcome,
            rule_ids=list(rule_ids),
            policy_version=policy_version,
            config_snapshot=config_snapshot,
            input_snapshot=input_snapshot,
            review_hash=review_hash,
            decided_by=decided_by,
            decided_at=stamped(at),
        )
    )


async def trip_breaker(conn: AsyncConnection, *, at: datetime | None) -> bool:
    """R13's trip signal (ADR-009): last in the lock order; concurrent trips are harmless.
    True only for the transaction that tripped it."""
    result = await conn.execute(
        update(policy_controls)
        .where(
            policy_controls.c.id == CONTROLS_ROW_ID, policy_controls.c.breaker_tripped_at.is_(None)
        )
        .values(breaker_tripped_at=stamped(at))
        .returning(policy_controls.c.id)
    )
    return result.one_or_none() is not None


async def _move(conn: AsyncConnection, run_id: uuid.UUID, to: RunStatus, **values: Any) -> None:
    require_transition(RunStatus.AGENT_STEP, to)
    result = await conn.execute(
        update(runs)
        .where(runs.c.id == run_id, runs.c.status == RunStatus.AGENT_STEP)
        .values(status=to, **values)
        .returning(runs.c.id)
    )
    if result.one_or_none() is None:
        raise RuntimeError(f"run {run_id} left AGENT_STEP while this turn held its conversation")


async def approve(
    conn: AsyncConnection,
    run_id: uuid.UUID,
    proposal: RefundProposal,
    review_hash: str,
    *,
    at: datetime | None,
) -> None:
    """``AGENT_STEP → APPROVED`` by policy: key and canonical payload with the approval."""
    await _move(
        conn,
        run_id,
        RunStatus.APPROVED,
        **approval_values(proposal),
        approval_source=ApprovalSource.POLICY,
        approved_at=stamped(at),
        review_hash=review_hash,
    )


async def await_review(
    conn: AsyncConnection,
    conversation_id: uuid.UUID,
    run_id: uuid.UUID,
    proposal: RefundProposal,
    review_hash: str,
    deadline: timedelta,
    *,
    at: datetime | None,
) -> None:
    """``AGENT_STEP → AWAIT_APPROVAL``: ``review_deadline`` and a ``pending_review`` event; no
    key yet (it's created when a reviewer approves, ADR-004 step 1)."""
    await _move(
        conn,
        run_id,
        RunStatus.AWAIT_APPROVAL,
        action_id=proposal.action_id,
        order_id=proposal.order_id,
        amount_minor=proposal.amount_minor,
        currency=proposal.currency,
        review_hash=review_hash,
        review_deadline=stamped(at) + deadline,
    )
    await conn.execute(
        insert(events).values(
            conversation_id=conversation_id,
            run_id=run_id,
            kind=PENDING_REVIEW,
            payload={"action_id": proposal.action_id},
            created_at=stamped(at),
        )
    )


async def escalate_proposal(
    conn: AsyncConnection, run_id: uuid.UUID, action_id: str, *, reason: str, at: datetime | None
) -> None:
    """``AGENT_STEP → ESCALATED``, nothing sent. Only the ``action_id`` goes on the run: the
    proposal itself is in the decision row's snapshot, and an amount R01 refused (≤ 0) would
    break the run's own CHECK and with it the escalation."""
    await _move(
        conn,
        run_id,
        RunStatus.ESCALATED,
        action_id=action_id,
        escalated_at=stamped(at),
        escalation_reason=escalations.checked(reason),
    )


async def _await_the_reviewers_run(
    conn: AsyncConnection,
    run_id: uuid.UUID,
    *,
    review_hash: str | None,
    review_revision: int,
    reviewer: str,
    now: datetime,
) -> Any | None:
    """ADR-003's compare-and-set, locked: still ``AWAIT_APPROVAL``, A03 ``review_revision``, A02
    not the run's own customer, and the deadline hasn't passed. A01 ``review_hash`` is checked
    only when given: approve binds to the exact proposal it names (ADR-031's request body
    carries it); decline doesn't send money, so the ADR only asks it to bind to a fresh
    ``review_revision``, not the hash. None means stale, already decided, or expired (the caller
    answers 409); nothing else about the row is read or changed here."""
    conditions = [
        runs.c.id == run_id,
        runs.c.status == RunStatus.AWAIT_APPROVAL,
        runs.c.review_revision == review_revision,
        runs.c.user_id != reviewer,
        runs.c.review_deadline > now,
    ]
    if review_hash is not None:
        conditions.append(runs.c.review_hash == review_hash)
    return (
        await conn.execute(
            select(
                runs.c.conversation_id,
                runs.c.action_id,
                runs.c.order_id,
                runs.c.amount_minor,
                runs.c.currency,
            )
            .where(*conditions)
            .with_for_update()
        )
    ).one_or_none()


async def reviewer_approve(
    conn: AsyncConnection,
    run_id: uuid.UUID,
    *,
    review_hash: str,
    review_revision: int,
    reviewer: str,
    now: datetime,
) -> bool:
    """``AWAIT_APPROVAL → APPROVED`` by a reviewer (ADR-031): a fresh idempotency key and
    canonical payload, the same shape ``approve`` writes for a policy auto-approval (ADR-004
    step 1). False means the caller answers 409; nothing is written."""
    row = await _await_the_reviewers_run(
        conn,
        run_id,
        review_hash=review_hash,
        review_revision=review_revision,
        reviewer=reviewer,
        now=now,
    )
    if row is None:
        return False
    require_transition(RunStatus.AWAIT_APPROVAL, RunStatus.APPROVED)
    proposal = RefundProposal(row.action_id, row.order_id, row.amount_minor, row.currency)
    await conn.execute(
        update(runs)
        .where(runs.c.id == run_id)
        .values(
            status=RunStatus.APPROVED,
            **approval_values(proposal),
            approval_source=ApprovalSource.REVIEWER,
            approved_by=reviewer,
            approved_at=stamped(now),
        )
    )
    await insert_decision(
        conn,
        run_id=run_id,
        action_id=proposal.action_id,
        stage=APPROVE_STAGE,
        outcome="APPROVED",
        rule_ids=(),
        policy_version=POLICY_VERSION,
        config_snapshot={},
        input_snapshot={},
        review_hash=review_hash,
        decided_by=reviewer,
        at=now,
    )
    return True


async def reviewer_decline(
    conn: AsyncConnection,
    run_id: uuid.UUID,
    *,
    review_revision: int,
    reviewer: str,
    reason: str,
    now: datetime,
) -> bool:
    """``AWAIT_APPROVAL → ESCALATED`` by a reviewer's decline: no refund, a person follows up
    (ADR-031). ADR-009's A02 + A03, not A01 (ADR-031's decline request carries no review_hash:
    no money moves, so it binds only to a fresh ``review_revision``, not the exact proposal
    terms). ``reason`` is the reviewer's own text, audit-only in the decision log's snapshot;
    ``escalation_reason`` stays a fixed, pattern-constrained code the customer never sees either
    way (ADR-009 non-disclosure). Unlike approve, nothing downstream (no worker claim) ever
    touches an ``ESCALATED`` run again, so the customer's ``review_declined`` reply is written
    here, in this same transaction, not left for something else to send later."""
    row = await _await_the_reviewers_run(
        conn,
        run_id,
        review_hash=None,
        review_revision=review_revision,
        reviewer=reviewer,
        now=now,
    )
    if row is None:
        return False
    require_transition(RunStatus.AWAIT_APPROVAL, RunStatus.ESCALATED)
    await conn.execute(
        update(runs)
        .where(runs.c.id == run_id)
        .values(
            status=RunStatus.ESCALATED,
            escalated_at=stamped(now),
            escalation_reason=escalations.checked(escalations.REVIEWER_DECLINED),
        )
    )
    await insert_decision(
        conn,
        run_id=run_id,
        action_id=row.action_id,
        stage=DECLINE_STAGE,
        outcome="DECLINED",
        rule_ids=(),
        policy_version=POLICY_VERSION,
        config_snapshot={},
        input_snapshot={"reason": reason},
        review_hash=None,
        decided_by=reviewer,
        at=now,
    )
    await append_event(
        conn,
        row.conversation_id,
        run_id,
        REPLY,
        {"template": ReplyTemplate.REVIEW_DECLINED.value},
        at=now,
    )
    return True


def breaker_trip_snapshot(inputs: ProposalInputs, config: PolicyConfig) -> dict[str, Any]:
    return jsonable(
        {
            "rule_id": RuleId.R13_CIRCUIT_BREAKER.value,
            "global_policy_approved_in_breaker_window_minor": (
                inputs.global_policy_approved_in_breaker_window_minor
            ),
            "amount_minor": inputs.proposal.amount_minor,
            "breaker_threshold_minor": config.breaker_threshold_minor,
            "now": inputs.now,
        }
    )
