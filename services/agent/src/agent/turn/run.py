"""One customer message, start to finish (ADR-022 S1): start, loop under the lease, finish.

A proposal finishes through ADR-009's proposal path (``turn.propose``) after the loop, with no
further model call. Memory (``turn.memory``): the window, the newest summary and the past-ticket
digest are read in the same short transaction; a summary the window calls for starts only after
the finish has released the lease (S6).

The turn never holds a database connection while waiting on the model (S4): the window is read
in its own short transaction, each tool call checks out its own connection, and the finish is
one fenced transaction. A turn that loses its lease or runs past its deadline writes nothing
more (``LOST``); the next message resumes the run.
"""

import logging
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum

from sqlalchemy.ext.asyncio import AsyncEngine

from agent.alerts import Alerter
from agent.core.policy import PolicyConfig, RefundProposal, WarrantVerdict
from agent.db import memory as memory_db
from agent.db import turns
from agent.db.claims import worker_transaction
from agent.db.clock import DATABASE_CLOCK, Clock, IdSource
from agent.db.proposal import new_action_id
from agent.db.turn_steps import StepRecorder
from agent.llm.pool import ProviderPool
from agent.llm.prices import PriceTable
from agent.llm.recording import CallContext, Recorder, RecordingModel
from agent.llm.types import Purpose
from agent.tools.contract import LostTurn
from agent.turn.finish import TryAgainCause, escalate_and_reply, reply_and_complete, reply_and_wait
from agent.turn.lease import TurnOverrun, hold_lease
from agent.turn.loop import Escalate, LoopContext, Propose, Reply, Wait, run_loop
from agent.turn.memory import (
    BackgroundTasks,
    SummaryDeps,
    SummaryJob,
    digest,
    plan_summary,
    write_summary,
)
from agent.turn.progress import Progress, TurnProgress, no_progress, report
from agent.turn.prompt import MessageEvent, build_messages, new_nonce, window
from agent.turn.propose import ProposalContext, ProposalStep, run_proposal
from agent.turn.settings import TurnSettings
from agent.turn.start import TurnIds, start_turn
from agent.turn.warrant_check import WarrantCheck, WarrantEnv, WarrantRequest, check_warrant

logger = logging.getLogger(__name__)

PROVIDER_FAILURES_ALERT = "conversation_provider_failures"


class TurnOutcome(StrEnum):
    ANSWERED_AT_START = "answered_at_start"  # a pending proposal or C01: no model call
    REPLIED = "replied"
    APPROVED = "approved"  # a proposal policy approved; the worker takes it from here
    AWAITING_REVIEW = "awaiting_review"  # a proposal waiting for a reviewer
    WAITING = "waiting"  # try_again (provider, deadline, proposal lock) or rephrase; AGENT_STEP
    ESCALATED = "escalated"
    LOST = "lost"  # the lease was lost or the turn overran; nothing more was written


@dataclass(frozen=True)
class TurnDeps:
    engine: AsyncEngine
    settings: TurnSettings
    pool: ProviderPool
    record: Recorder
    prices: PriceTable
    alerter: Alerter
    policy: PolicyConfig
    monotonic: Callable[[], float] = field(default=time.monotonic)
    # Summaries the turn starts after its lease is released (ADR-022 S6).
    background: BackgroundTasks = field(default_factory=BackgroundTasks)
    # Time, run ids and fence nonces (ADR-026 S3): production's database clock, uuid4 and a
    # random nonce; the eval runner passes its logical clock and seeded sources.
    clock: Clock = DATABASE_CLOCK
    new_id: IdSource = field(default=uuid.uuid4)
    nonce: Callable[[], str] = field(default=new_nonce)
    # ADR-029 W01: production asks the warrant model; tests not about it may inject a stub.
    warrant: WarrantCheck = field(default=check_warrant)
    # ADR-031: states the chat stream shows; nothing by default.
    progress: Progress = field(default=no_progress)


@dataclass(frozen=True)
class Checked:
    """A proposal with its ``action_id``, built when the loop handed it over, and the warrant
    verdict bound to it (ADR-029 S2)."""

    proposal: RefundProposal
    verdict: WarrantVerdict


FinishOutcome = Reply | Wait | Escalate | Checked


@dataclass(frozen=True)
class TurnResult:
    ids: TurnIds
    outcome: TurnOutcome


async def run_turn(
    deps: TurnDeps, *, conversation_id: uuid.UUID, user: str, message: str
) -> TurnResult:
    started = await start_turn(
        deps.engine,
        deps.settings,
        conversation_id=conversation_id,
        user=user,
        message=message,
        clock=deps.clock,
        new_id=deps.new_id,
    )
    ids = started.ids
    report(deps.progress, TurnProgress.STARTED)
    if started.answered is not None:
        return TurnResult(ids, TurnOutcome.ANSWERED_AT_START)
    deadline = deps.monotonic() + deps.settings.deadline.total_seconds()
    try:
        outcome, job = await hold_lease(
            deps.engine,
            deps.settings,
            ids,
            deadline,
            lambda: _work(deps, ids, user, deadline),
            monotonic=deps.monotonic,
        )
        finished = await _finish(deps, ids, user, outcome)
    except (LostTurn, TurnOverrun) as lost:
        logger.warning("turn %s gave up its conversation: %s", ids.turn_id, lost)
        return TurnResult(ids, TurnOutcome.LOST)
    if job is not None:  # the lease is released: the summary holds nothing the next turn needs
        deps.background.spawn(write_summary(_summary_deps(deps), job))
    return TurnResult(ids, finished)


def _summary_deps(deps: TurnDeps) -> SummaryDeps:
    return SummaryDeps(
        deps.engine,
        deps.settings,
        deps.pool,
        deps.record,
        deps.prices,
        deps.monotonic,
        clock=deps.clock,
        nonce=deps.nonce,
    )


async def _work(
    deps: TurnDeps, ids: TurnIds, user: str, deadline: float
) -> tuple[FinishOutcome, SummaryJob | None]:
    settings = deps.settings
    async with worker_transaction(
        deps.engine,
        statement_timeout=settings.statement_timeout,
        lock_timeout=settings.lock_timeout,
    ) as conn:
        summary = await memory_db.latest_summary(conn, ids.conversation_id)
        covered = None if summary is None else summary.covers_through_event_id
        rows = await turns.window_events(
            conn, ids.conversation_id, settings.window_messages, covered
        )
        past = await memory_db.past_runs(
            conn, user, exclude_run=ids.run_id, limit=settings.digest_tickets
        )
    events = [MessageEvent(kind, payload, event_id) for event_id, kind, payload in rows]
    history = window(events, max_chars=settings.window_max_chars, covered_through=covered)
    job = plan_summary((ids.conversation_id, ids.run_id, ids.turn_id), events, summary, settings)
    nonce = deps.nonce()  # one per turn: the prompt's fences and the tool results' share it
    messages = build_messages(
        history,
        nonce=nonce,
        digest=digest(past),
        summary=None if summary is None else summary.text,
    )
    pooled = deps.pool.model_for(Purpose.TURN)
    model = RecordingModel(
        pooled,
        provider=pooled.provider,
        model=pooled.model_name,
        record=deps.record,
        context=CallContext(ids.conversation_id, ids.run_id, ids.turn_id),
        prices=deps.prices,
        monotonic=deps.monotonic,
    )
    context = LoopContext(
        deps.engine,
        settings,
        ids,
        user,
        model,
        deadline,
        deps.monotonic,
        deps.clock,
        nonce,
        deps.progress,
        StepRecorder(
            deps.engine,
            statement_timeout=settings.statement_timeout,
            lock_timeout=settings.lock_timeout,
        ),
    )
    outcome = await run_loop(context, messages)
    if isinstance(outcome, Propose):
        report(deps.progress, TurnProgress.CHECKING_REFUND)
        return await _check(deps, ids, user, outcome, deadline), job
    return outcome, job


async def _check(
    deps: TurnDeps, ids: TurnIds, user: str, outcome: Propose, deadline: float
) -> Checked:
    args = outcome.args
    proposal = RefundProposal(new_action_id(), args.order_id, args.amount_minor, args.currency)
    env = WarrantEnv(
        deps.engine, deps.settings, deps.pool, deps.record, deps.prices, deps.monotonic, deps.nonce
    )
    request = WarrantRequest(ids.conversation_id, ids.run_id, ids.turn_id, user, proposal, deadline)
    return Checked(proposal, await deps.warrant(env, request))


PROPOSAL_OUTCOMES = {
    ProposalStep.APPROVED: TurnOutcome.APPROVED,
    ProposalStep.AWAITING_REVIEW: TurnOutcome.AWAITING_REVIEW,
    ProposalStep.ESCALATED: TurnOutcome.ESCALATED,
    ProposalStep.TRY_AGAIN: TurnOutcome.WAITING,
}


async def _finish(deps: TurnDeps, ids: TurnIds, user: str, outcome: FinishOutcome) -> TurnOutcome:
    if isinstance(outcome, Checked):
        context = ProposalContext(
            deps.engine, deps.settings, deps.policy, deps.alerter, ids, user, deps.clock
        )
        return PROPOSAL_OUTCOMES[await run_proposal(context, outcome.proposal, outcome.verdict)]
    if isinstance(outcome, Reply):
        await reply_and_complete(deps.engine, deps.settings, ids, outcome.text, clock=deps.clock)
        return TurnOutcome.REPLIED
    if isinstance(outcome, Escalate):
        await escalate_and_reply(deps.engine, deps.settings, ids, outcome.reason, clock=deps.clock)
        return TurnOutcome.ESCALATED
    await reply_and_wait(
        deps.engine, deps.settings, ids, outcome.template, outcome.cause, clock=deps.clock
    )
    _alert(deps, ids, outcome)
    if outcome.cause is TryAgainCause.PROVIDER:
        await _alert_on_repeated_provider_failures(deps, ids)
    return TurnOutcome.WAITING


def _alert(deps: TurnDeps, ids: TurnIds, outcome: Wait) -> None:
    if outcome.alert is not None:
        deps.alerter.alert(
            outcome.alert, run_id=ids.run_id, conversation_id=str(ids.conversation_id)
        )


async def _alert_on_repeated_provider_failures(deps: TurnDeps, ids: TurnIds) -> None:
    """ADR-022 Part 2: "this customer can't get an answer" is visible before anything escalates."""
    threshold = deps.settings.provider_failure_alert_after
    async with worker_transaction(
        deps.engine,
        statement_timeout=deps.settings.statement_timeout,
        lock_timeout=deps.settings.lock_timeout,
    ) as conn:
        streak = await turns.trailing_provider_failures(conn, ids.conversation_id, threshold)
    if streak >= threshold:
        deps.alerter.alert(
            PROVIDER_FAILURES_ALERT,
            run_id=ids.run_id,
            conversation_id=str(ids.conversation_id),
            in_a_row=streak,
        )
