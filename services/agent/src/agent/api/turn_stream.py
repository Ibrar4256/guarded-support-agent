"""One turn as a stream (ADR-031 Parts 1 and 2).

The turn runs in a task the app holds, never inside the HTTP response: when a client goes away,
only the response stops reading, and the turn finishes, stores its outcome and releases its lease.
The response waits for the turn to report ``started`` (its start transaction committed) before
it begins, so a turn that can't start becomes a real status: 404, 409, 422 or 503. Then it
streams the turn's progress (states the code controls, no id), the events the turn stored for
the customer (with their ``events`` ids, so a client resumes the conversation stream from the
last one), and ``done``.
"""

import asyncio
import json
import logging
import math
import uuid
from collections.abc import AsyncIterator, Coroutine, Mapping
from typing import Any

from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from agent.api.errors import ApiError
from agent.api.projection import customer_view
from agent.db.conversations import turn_outcome_events
from agent.turn.progress import TurnProgress
from agent.turn.run import TurnResult
from agent.turn.settings import TurnSettings
from agent.turn.start import (
    ConversationNotFound,
    LimitExceeded,
    MessageRejected,
    TurnInProgress,
)
from agent.worker.presend import is_lock_timeout

logger = logging.getLogger(__name__)

STREAM_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
MESSAGE_ERRORS = {"empty": "message_empty", "too_long": "message_too_long"}


class TurnTasks:
    """The turns running in this process, held so none is collected mid-run; shutdown waits on
    them (ADR-031)."""

    def __init__(self) -> None:
        self._running: set[asyncio.Task[TurnResult]] = set()

    def start(self, turn: Coroutine[Any, Any, TurnResult]) -> asyncio.Task[TurnResult]:
        task = asyncio.create_task(turn)
        self._running.add(task)
        task.add_done_callback(self._finished)
        return task

    @property
    def running(self) -> frozenset[asyncio.Task[TurnResult]]:
        return frozenset(self._running)

    async def finish(self, timeout: float) -> None:
        """Waits for the running turns, at most ``timeout`` seconds; a turn still running after
        that loses nothing a later turn needs: its lease expires (ADR-008)."""
        running = self.running
        if not running:
            return
        _, late = await asyncio.wait(running, timeout=timeout)
        if late:
            logger.warning(
                "%d turns still running at shutdown; their leases will expire", len(late)
            )

    def _finished(self, task: asyncio.Task[TurnResult]) -> None:
        self._running.discard(task)
        if task.cancelled():
            return
        error = task.exception()  # retrieved here, so a turn nobody streamed still logs
        if error is not None and start_error(error, None) is None:
            logger.error("a turn failed", exc_info=error)


def start_error(error: BaseException, settings: TurnSettings | None) -> ApiError | None:
    """The status for a turn that couldn't start, or None for any other failure."""
    if isinstance(error, ConversationNotFound):  # missing or another customer's: the same bytes
        return ApiError(404, "not_found")
    if isinstance(error, TurnInProgress):
        return ApiError(409, "reply_in_progress")
    if isinstance(error, MessageRejected):
        return ApiError(422, MESSAGE_ERRORS.get(error.reason, "invalid_request"))
    if isinstance(error, LimitExceeded):
        wait = max(1, math.ceil(error.retry_after.total_seconds()))
        return ApiError(429, error.reason, {"Retry-After": str(wait)})
    if isinstance(error, DBAPIError) and is_lock_timeout(error):
        wait = 1 if settings is None else math.ceil(settings.lock_timeout.total_seconds())
        return ApiError(503, "try_again", {"Retry-After": str(max(1, wait))})
    return None


async def wait_until_started(
    task: asyncio.Task[TurnResult], progress: "asyncio.Queue[TurnProgress]", settings: TurnSettings
) -> None:
    """Returns once the turn reports ``started``; raises the status for a turn that can't."""
    first = asyncio.ensure_future(progress.get())
    try:
        await asyncio.wait({task, first}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        if not first.done():
            first.cancel()
    if first.done() and not first.cancelled():
        return  # STARTED: the stream reports it first
    error = task.exception()
    if error is None:
        raise RuntimeError("the turn finished without reporting that it started")
    raise start_error(error, settings) or error


def sse(kind: str, data: Mapping[str, Any], event_id: int | None = None) -> bytes:
    lines = [] if event_id is None else [f"id: {event_id}"]
    lines += [f"event: {kind}", f"data: {json.dumps(data, separators=(',', ':'))}"]
    return ("\n".join(lines) + "\n\n").encode()


async def stream_turn(
    engine: AsyncEngine,
    task: asyncio.Task[TurnResult],
    progress: "asyncio.Queue[TurnProgress]",
    conversation: uuid.UUID,
    snapshot: int,
) -> AsyncIterator[bytes]:
    """The response body. Cancelled when the client goes away; the turn's task never is."""
    getter: asyncio.Future[TurnProgress] | None = None
    try:
        yield sse("status", {"state": TurnProgress.STARTED})
        while True:
            getter = asyncio.ensure_future(progress.get())
            await asyncio.wait({getter, task}, return_when=asyncio.FIRST_COMPLETED)
            if not getter.done():
                break
            yield sse("status", {"state": getter.result()})
            getter = None
        while not progress.empty():  # states reported just before the turn ended
            yield sse("status", {"state": progress.get_nowait()})
        outcome: list[tuple[int, str, dict[str, Any]]] = []
        if not task.cancelled() and task.exception() is None:
            async with engine.connect() as conn:
                outcome = await turn_outcome_events(
                    conn, conversation, task.result().ids.run_id, snapshot
                )
        for event_id, kind, payload in outcome:
            view = customer_view(kind, payload)
            if view is not None:
                yield sse(kind, view, event_id)
        yield sse("done", {"stored": bool(outcome)})
    finally:
        if getter is not None and not getter.done():
            getter.cancel()
