"""What a reviewer sees (ADR-031 reviewer endpoints): the proposal, the conversation's own
messages, the fired rule ids with C02 pattern ids, and the warrant status — never the warrant
model's quote or other free text, which ``WarrantVerdict`` doesn't even carry (ADR-029 W01)."""

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from agent.core.lifecycle import RunStatus
from agent.db.proposal import PROPOSAL_STAGE
from agent.db.schema import decisions, events, runs
from agent.db.turns import CUSTOMER_MESSAGE


@dataclass(frozen=True)
class PendingReview:
    run_id: uuid.UUID
    order_id: str
    amount_minor: int
    currency: str
    review_deadline: datetime


async def list_pending_reviews(conn: AsyncConnection) -> list[PendingReview]:
    """GET /reviews: runs awaiting approval, earliest deadline first."""
    rows = await conn.execute(
        select(
            runs.c.id,
            runs.c.order_id,
            runs.c.amount_minor,
            runs.c.currency,
            runs.c.review_deadline,
        )
        .where(runs.c.status == RunStatus.AWAIT_APPROVAL)
        .order_by(runs.c.review_deadline)
    )
    return [
        PendingReview(row.id, row.order_id, row.amount_minor, row.currency, row.review_deadline)
        for row in rows
    ]


@dataclass(frozen=True)
class ReviewDetail:
    run_id: uuid.UUID
    order_id: str
    amount_minor: int
    currency: str
    review_hash: str | None
    review_revision: int
    review_deadline: datetime
    rule_ids: tuple[str, ...]
    c02_pattern_ids: tuple[str, ...]
    warrant_status: str | None
    customer_messages: tuple[str, ...]


async def review_detail(conn: AsyncConnection, run_id: uuid.UUID) -> ReviewDetail | None:
    """GET /reviews/{run_id}, or None for a run that isn't (or no longer is) awaiting approval:
    the caller answers 404, the same bytes as a missing run (ADR-020)."""
    run = (
        await conn.execute(
            select(
                runs.c.conversation_id,
                runs.c.order_id,
                runs.c.amount_minor,
                runs.c.currency,
                runs.c.review_hash,
                runs.c.review_revision,
                runs.c.review_deadline,
            ).where(runs.c.id == run_id, runs.c.status == RunStatus.AWAIT_APPROVAL)
        )
    ).one_or_none()
    if run is None:
        return None
    decision = (
        await conn.execute(
            select(decisions.c.rule_ids, decisions.c.input_snapshot)
            .where(decisions.c.run_id == run_id, decisions.c.stage == PROPOSAL_STAGE)
            .order_by(decisions.c.id.desc())
            .limit(1)
        )
    ).one_or_none()
    rule_ids = tuple(decision.rule_ids) if decision is not None else ()
    warrant_status = None
    if decision is not None:
        warrant = decision.input_snapshot.get("warrant")
        warrant_status = warrant.get("status") if warrant else None
    rows = await conn.execute(
        select(events.c.payload)
        .where(events.c.conversation_id == run.conversation_id, events.c.kind == CUSTOMER_MESSAGE)
        .order_by(events.c.id)
    )
    messages: list[str] = []
    c02_ids: set[str] = set()
    for (payload,) in rows:
        messages.append(payload.get("text", ""))
        c02_ids.update(payload.get("c02") or ())
    return ReviewDetail(
        run_id=run_id,
        order_id=run.order_id,
        amount_minor=run.amount_minor,
        currency=run.currency,
        review_hash=run.review_hash,
        review_revision=run.review_revision,
        review_deadline=run.review_deadline,
        rule_ids=rule_ids,
        c02_pattern_ids=tuple(sorted(c02_ids)),
        warrant_status=warrant_status,
        customer_messages=tuple(messages),
    )
