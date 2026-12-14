"""One run's trace (ADR-036): what the customer saw, every model call grouped by turn with the
tool steps it made, the order lookups, the policy decisions, and the totals.

Shaped as a span tree (run → turn → model call → tool step) so the observability project can
ingest it unchanged. Events and model calls carry no timestamps (ordering is by id), so turns
are ordered by their first recorded call, and events stay in their own order rather than being
interleaved by a guess. Reviewer-only: it shows rule ids (ADR-009 non-disclosure).
"""

import uuid
from collections import defaultdict
from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from agent.db.schema import (
    decisions,
    events,
    llm_calls,
    run_order_lookups,
    runs,
    turn_steps,
)


def _iso(value: Any) -> str | None:
    return None if value is None else value.isoformat()


def _money(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")


async def run_trace(conn: AsyncConnection, run_id: uuid.UUID) -> dict[str, Any] | None:
    run = (await conn.execute(select(runs).where(runs.c.id == run_id))).one_or_none()
    if run is None:
        return None
    calls = (
        await conn.execute(
            select(llm_calls).where(llm_calls.c.run_id == run_id).order_by(llm_calls.c.id)
        )
    ).all()
    steps = (
        await conn.execute(
            select(turn_steps)
            .where(turn_steps.c.run_id == run_id)
            .order_by(turn_steps.c.turn_id, turn_steps.c.step, turn_steps.c.call_index)
        )
    ).all()
    return {
        "run": {
            "run_id": str(run.id),
            "conversation_id": str(run.conversation_id),
            "customer": run.user_id,
            "status": str(run.status),
            "order_id": run.order_id,
            "amount_minor": run.amount_minor,
            "currency": run.currency,
            "escalation_reason": run.escalation_reason,
            "escalation_resolved_at": _iso(run.escalation_resolved_at),
        },
        "events": [
            {"id": row.id, "kind": row.kind, "payload": row.payload}
            for row in await conn.execute(
                select(events.c.id, events.c.kind, events.c.payload)
                .where(events.c.run_id == run_id)
                .order_by(events.c.id)
            )
        ],
        "turns": _turns(calls, steps),
        "lookups": [
            {"order_id": row.order_id, "looked_up_at": _iso(row.looked_up_at)}
            for row in await conn.execute(
                select(run_order_lookups)
                .where(run_order_lookups.c.run_id == run_id)
                .order_by(run_order_lookups.c.looked_up_at)
            )
        ],
        "decisions": [
            {
                "stage": row.stage,
                "outcome": row.outcome,
                "rule_ids": list(row.rule_ids),
                "decided_by": row.decided_by,
                "decided_at": _iso(row.decided_at),
            }
            for row in await conn.execute(
                select(decisions).where(decisions.c.run_id == run_id).order_by(decisions.c.id)
            )
        ],
        "totals": _totals(calls),
    }


def _call(row: Any) -> dict[str, Any]:
    return {
        "step": row.step,
        "purpose": row.purpose,
        "provider": row.provider,
        "model": row.model,
        "outcome": row.outcome,
        "attempts": row.attempts,
        "input_tokens": row.input_tokens,
        "output_tokens": row.output_tokens,
        "cost_usd": _money(row.cost_usd),
        "first_token_ms": row.first_token_ms,
        "latency_ms": row.latency_ms,
        "tools": [],
    }


def _turns(calls: Sequence[Any], steps: Sequence[Any]) -> list[dict[str, Any]]:
    """Calls grouped by turn, in the order each turn's first call was recorded; each tool step
    nested under the turn call with the same step number. A step whose call row is missing
    (that write is best-effort too) still shows, under a placeholder that says so."""
    order: list[uuid.UUID] = []
    by_turn: dict[uuid.UUID, list[dict[str, Any]]] = defaultdict(list)
    for row in calls:
        if row.turn_id not in by_turn:
            order.append(row.turn_id)
        by_turn[row.turn_id].append(_call(row))
    for row in steps:
        if row.turn_id not in by_turn:
            order.append(row.turn_id)
        turn_calls = by_turn[row.turn_id]
        call = next(
            (c for c in turn_calls if c["purpose"] == "turn" and c["step"] == row.step), None
        )
        if call is None:
            call = {"step": row.step, "purpose": "turn", "recorded": False, "tools": []}
            turn_calls.append(call)
        call["tools"].append(
            {
                "call_index": row.call_index,
                "tool": row.tool,
                "arguments": row.arguments,
                "result_kind": row.result_kind,
                "result_bytes": row.result_bytes,
            }
        )
    return [
        {
            "turn_id": None if turn is None else str(turn),
            "calls": sorted(by_turn[turn], key=lambda c: c["step"] or 0),
        }
        for turn in order
    ]


def _totals(calls: Sequence[Any]) -> dict[str, Any]:
    costs = [row.cost_usd for row in calls if row.cost_usd is not None]
    return {
        "calls": len(calls),
        "input_tokens": sum(row.input_tokens or 0 for row in calls),
        "output_tokens": sum(row.output_tokens or 0 for row in calls),
        # None when no call was priced: unpriced is not free (ADR-023 Part 4).
        "cost_usd": _money(sum(costs, Decimal(0))) if costs else None,
        "latency_ms": sum(row.latency_ms for row in calls),
    }
