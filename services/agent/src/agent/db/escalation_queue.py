"""Resolving escalations (ADR-034, building ADR-009's "a reviewer can resolve any run with
``escalated_at`` or ``c01_flagged_at`` set"): the open escalations a reviewer sees, and the
resolve that ends R18's stickiness for that run.

Resolving tells the customer nothing and refunds nothing (ADR-009 v1: a person handles it out
of band). Only a run that isn't in flight can be resolved (``ESCALATED`` or ``COMPLETED``), so a
flagged run still awaiting review goes through approve/decline first. No customer lock: a
proposal evaluated concurrently sees the escalation as unresolved, which only sends it to
review, the safe direction.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from agent.core.lifecycle import RunStatus
from agent.core.policy import POLICY_VERSION
from agent.db.clock import stamped
from agent.db.proposal import insert_decision
from agent.db.schema import runs

RESOLUTION_STAGE = "escalation_resolution"
RESOLVED = "RESOLVED"
RESOLVABLE_STATUSES = (RunStatus.ESCALATED, RunStatus.COMPLETED)

_OPEN = and_(
    runs.c.escalation_resolved_at.is_(None),
    or_(runs.c.escalated_at.is_not(None), runs.c.c01_flagged_at.is_not(None)),
    runs.c.status.in_(RESOLVABLE_STATUSES),
)


@dataclass(frozen=True)
class OpenEscalation:
    run_id: uuid.UUID
    customer: str
    status: str
    reason: str | None  # internal code; reviewers may see it, customers never do (ADR-009)
    flagged_at: datetime  # escalated_at, or c01_flagged_at when the run never escalated
    order_id: str | None
    amount_minor: int | None
    currency: str | None


async def list_open_escalations(conn: AsyncConnection) -> list[OpenEscalation]:
    """GET /escalations: unresolved, resolvable runs, oldest first."""
    flagged_at = func.coalesce(runs.c.escalated_at, runs.c.c01_flagged_at)
    rows = await conn.execute(
        select(
            runs.c.id,
            runs.c.user_id,
            runs.c.status,
            runs.c.escalation_reason,
            flagged_at.label("flagged_at"),
            runs.c.order_id,
            runs.c.amount_minor,
            runs.c.currency,
        )
        .where(_OPEN)
        .order_by(flagged_at, runs.c.id)
    )
    return [
        OpenEscalation(
            run_id=row.id,
            customer=row.user_id,
            status=str(row.status),
            reason=row.escalation_reason,
            flagged_at=row.flagged_at,
            order_id=row.order_id,
            amount_minor=row.amount_minor,
            currency=row.currency,
        )
        for row in rows
    ]


async def resolve_escalation(
    conn: AsyncConnection, run_id: uuid.UUID, *, reviewer: str, note: str, now: datetime
) -> bool:
    """One conditional update and its decision row, in the caller's transaction. False when the
    run is missing, already resolved, never escalated or flagged, or still in flight: the
    endpoint answers all of those the same way. ``note`` is the reviewer's own text, audit-only
    in the decision's snapshot, like a decline's reason."""
    row = (
        await conn.execute(
            update(runs)
            .where(runs.c.id == run_id, _OPEN)
            .values(escalation_resolved_at=stamped(now), escalation_resolved_by=reviewer)
            .returning(runs.c.action_id)
        )
    ).one_or_none()
    if row is None:
        return False
    await insert_decision(
        conn,
        run_id=run_id,
        action_id=row.action_id,
        stage=RESOLUTION_STAGE,
        outcome=RESOLVED,
        rule_ids=(),
        policy_version=POLICY_VERSION,
        config_snapshot={},
        input_snapshot={"note": note},
        review_hash=None,
        decided_by=reviewer,
        at=now,
    )
    return True
