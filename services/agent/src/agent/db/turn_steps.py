"""Writing ``turn_steps`` rows (ADR-036): which tool the model called at each step of a turn,
with which arguments, and what kind of result came back.

Best-effort, like ``llm_calls``: its own short, timeout-bounded transaction, never part of the
turn's, and a failure is logged and swallowed, because a trace must never fail the turn it
describes. Arguments are the validated tool arguments (identity-free by schema, ADR-020); a
malformed call stores none, since its arguments are unvalidated model output. Result bodies are
never stored, only their kind and size.
"""

import json
import logging
import uuid
from dataclasses import asdict, dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncEngine

from agent.db.claims import worker_transaction
from agent.db.schema import turn_steps

logger = logging.getLogger(__name__)

OK = "ok"
PROPOSAL = "proposal"
ESCALATION = "escalation"
MALFORMED = "malformed"
TRACE_WRITE_FAILED = "turn_step_not_recorded"


@dataclass(frozen=True)
class StepRecord:
    conversation_id: uuid.UUID
    run_id: uuid.UUID
    turn_id: uuid.UUID
    step: int  # the turn's n-th model call, the same n as llm_calls.step
    call_index: int  # the call's position in that response
    tool: str
    arguments: dict[str, Any] | None  # None exactly when the call was malformed
    result_kind: str
    result_bytes: int | None


def result_kind(result: str) -> str:
    """A read tool's result kind: its ``error`` code when it has one, otherwise ``ok``."""
    try:
        parsed = json.loads(result)
    except ValueError:
        return OK
    error = parsed.get("error") if isinstance(parsed, dict) else None
    return str(error) if isinstance(error, str) and error else OK


class StepRecorder:
    def __init__(
        self, engine: AsyncEngine, *, statement_timeout: timedelta, lock_timeout: timedelta
    ) -> None:
        self._engine = engine
        self._statement_timeout = statement_timeout
        self._lock_timeout = lock_timeout

    async def __call__(self, records: list[StepRecord]) -> None:
        if not records:
            return
        try:
            async with worker_transaction(
                self._engine,
                statement_timeout=self._statement_timeout,
                lock_timeout=self._lock_timeout,
            ) as conn:
                await conn.execute(insert(turn_steps), [asdict(r) for r in records])
        except Exception:  # telemetry must never fail the turn it describes; logged, counted
            logger.warning(
                "%s: %d step(s) of turn %s",
                TRACE_WRITE_FAILED,
                len(records),
                records[0].turn_id,
                exc_info=True,
                extra={TRACE_WRITE_FAILED: len(records)},
            )
