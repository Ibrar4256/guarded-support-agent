"""The chat API's app (ADR-031): every route verifies the caller's token itself (ADR-003), and the
user is the token's ``sub``, never anything the request or the model supplies."""

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Annotated

from fastapi import Depends, FastAPI, Header, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt
from sqlalchemy.ext.asyncio import AsyncEngine

from agent.api.auth import Principal, Role, TokenVerifier, bearer_token
from agent.api.errors import HANDLERS, NO_ACCOUNT, STALE_REVIEW, WRONG_ROLE, ApiError
from agent.api.event_stream import stream_events
from agent.api.projection import customer_view
from agent.api.settings import StreamSettings
from agent.api.turn_stream import STREAM_HEADERS, TurnTasks, stream_turn, wait_until_started
from agent.db import escalation_queue, reviews, trace
from agent.db.conversations import (
    create_conversation,
    customer_exists,
    last_event_id,
    list_conversations,
)
from agent.db.presend import db_now
from agent.db.proposal import reviewer_approve, reviewer_decline
from agent.db.turns import owns_conversation
from agent.turn.progress import TurnProgress
from agent.turn.run import TurnDeps, run_turn


class MessageIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    text: str


class ApproveIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    review_hash: str
    review_revision: int


class DeclineIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    reason: str
    review_revision: int


class ResolveIn(BaseModel):
    """ADR-034: the reviewer's note is required; it's audit-only, like a decline's reason."""

    model_config = ConfigDict(extra="forbid", strict=True)
    note: str = Field(min_length=1)


def create_app(
    *,
    engine: AsyncEngine,
    verifier: TokenVerifier,
    turn_deps: TurnDeps,
    stream: StreamSettings,
    allowed_origins: frozenset[str],
) -> FastAPI:
    turns = TurnTasks()
    closers: list[Callable[[], Awaitable[None]]] = []

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        # Running turns finish before anything they use is closed; then their summaries.
        settings = turn_deps.settings
        await turns.finish((settings.deadline + settings.statement_timeout).total_seconds())
        await turn_deps.background.drain(settings.summary_deadline.total_seconds())
        for close in closers:
            await close()

    # No interactive docs or public spec: the contract is ADR-031, not a browsable surface.
    app = FastAPI(title="agent", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    # The frontend calls this API from the browser, cross-origin (ADR-003's `azp` origins are
    # exactly its own frontend origins, so they double as the CORS allowlist); the client reads
    # `Retry-After` on a 429/503, which isn't CORS-safelisted by default.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(allowed_origins),
        allow_methods=["GET", "POST"],
        allow_headers=["Authorization", "Content-Type", "Last-Event-ID"],
        expose_headers=["Retry-After"],
    )
    for error, handler in HANDLERS.items():
        app.add_exception_handler(error, handler)
    app.state.turns = turns
    app.state.closers = closers  # run at shutdown, after the turns (engine, HTTP client)

    async def authenticated(request: Request) -> Principal:
        return await verifier.verify(bearer_token(request.headers.get("authorization")))

    async def customer(principal: Annotated[Principal, Depends(authenticated)]) -> Principal:
        if principal.role is not Role.CUSTOMER:
            raise ApiError(403, WRONG_ROLE)
        return principal

    Customer = Annotated[Principal, Depends(customer)]

    async def reviewer(principal: Annotated[Principal, Depends(authenticated)]) -> Principal:
        if principal.role is not Role.REVIEWER:
            raise ApiError(403, WRONG_ROLE)
        return principal

    Reviewer = Annotated[Principal, Depends(reviewer)]

    @app.post("/conversations")
    async def new_conversation(caller: Customer) -> JSONResponse:
        conversation = uuid.uuid4()
        async with engine.begin() as conn:
            if not await customer_exists(conn, caller.user_id):
                raise ApiError(403, NO_ACCOUNT)
            await create_conversation(conn, caller.user_id, conversation)
        return JSONResponse(status_code=201, content={"id": str(conversation)})

    @app.get("/conversations")
    async def own_conversations(caller: Customer) -> JSONResponse:
        async with engine.connect() as conn:
            if not await customer_exists(conn, caller.user_id):
                raise ApiError(403, NO_ACCOUNT)
            rows = await list_conversations(conn, caller.user_id)
        items = []
        for cid, at, kind, payload in rows:
            preview = None
            if kind is not None and payload is not None:
                preview = customer_view(kind, payload)
            items.append(
                {
                    "id": str(cid),
                    "created_at": at.isoformat(),
                    "preview": {"kind": kind, **preview} if preview is not None else None,
                }
            )
        return JSONResponse(content={"conversations": items})

    @app.post("/conversations/{conversation_id}/messages")
    async def post_message(
        conversation_id: uuid.UUID, message: MessageIn, caller: Customer
    ) -> StreamingResponse:
        async with engine.connect() as conn:
            if not await customer_exists(conn, caller.user_id):
                raise ApiError(403, NO_ACCOUNT)
            snapshot = await last_event_id(conn, conversation_id)
        progress: asyncio.Queue[TurnProgress] = asyncio.Queue()
        task = turns.start(
            run_turn(
                replace(turn_deps, progress=progress.put_nowait),
                conversation_id=conversation_id,
                user=caller.user_id,
                message=message.text,
            )
        )
        await wait_until_started(task, progress, turn_deps.settings)
        return StreamingResponse(
            stream_turn(engine, task, progress, conversation_id, snapshot),
            media_type="text/event-stream",
            headers=STREAM_HEADERS,
        )

    @app.get("/conversations/{conversation_id}/events")
    async def conversation_events(
        conversation_id: uuid.UUID,
        caller: Customer,
        last_event_id: Annotated[NonNegativeInt, Header()] = 0,
    ) -> StreamingResponse:
        async with engine.connect() as conn:
            if not await customer_exists(conn, caller.user_id):
                raise ApiError(403, NO_ACCOUNT)
            if not await owns_conversation(conn, conversation_id, caller.user_id):
                raise ApiError(404, "not_found")  # missing or another customer's: the same bytes
        return StreamingResponse(
            stream_events(engine, conversation_id, last_event_id, stream),
            media_type="text/event-stream",
            headers=STREAM_HEADERS,
        )

    @app.get("/reviews")
    async def pending_reviews(_: Reviewer) -> JSONResponse:
        async with engine.connect() as conn:
            queue = await reviews.list_pending_reviews(conn)
        items = [
            {
                "run_id": str(item.run_id),
                "order_id": item.order_id,
                "amount_minor": item.amount_minor,
                "currency": item.currency,
                "review_deadline": item.review_deadline.isoformat(),
            }
            for item in queue
        ]
        return JSONResponse(content={"reviews": items})

    @app.get("/reviews/{run_id}")
    async def review(run_id: uuid.UUID, _: Reviewer) -> JSONResponse:
        async with engine.connect() as conn:
            detail = await reviews.review_detail(conn, run_id)
        if detail is None:
            raise ApiError(404, "not_found")
        return JSONResponse(
            content={
                "run_id": str(detail.run_id),
                "order_id": detail.order_id,
                "amount_minor": detail.amount_minor,
                "currency": detail.currency,
                "review_hash": detail.review_hash,
                "review_revision": detail.review_revision,
                "review_deadline": detail.review_deadline.isoformat(),
                "rule_ids": list(detail.rule_ids),
                "c02_pattern_ids": list(detail.c02_pattern_ids),
                "warrant_status": detail.warrant_status,
                "customer_messages": list(detail.customer_messages),
            }
        )

    @app.post("/reviews/{run_id}/approve")
    async def approve_review(run_id: uuid.UUID, body: ApproveIn, caller: Reviewer) -> JSONResponse:
        async with engine.begin() as conn:
            if await reviews.review_detail(conn, run_id) is None:
                raise ApiError(404, "not_found")
            now = await db_now(conn)
            ok = await reviewer_approve(
                conn,
                run_id,
                review_hash=body.review_hash,
                review_revision=body.review_revision,
                reviewer=caller.user_id,
                now=now,
            )
            if not ok:
                raise ApiError(409, STALE_REVIEW)
        return JSONResponse(content={"status": "approved"})

    @app.post("/reviews/{run_id}/decline")
    async def decline_review(run_id: uuid.UUID, body: DeclineIn, caller: Reviewer) -> JSONResponse:
        async with engine.begin() as conn:
            if await reviews.review_detail(conn, run_id) is None:
                raise ApiError(404, "not_found")
            now = await db_now(conn)
            ok = await reviewer_decline(
                conn,
                run_id,
                review_revision=body.review_revision,
                reviewer=caller.user_id,
                reason=body.reason,
                now=now,
            )
            if not ok:
                raise ApiError(409, STALE_REVIEW)
        return JSONResponse(content={"status": "declined"})

    @app.get("/escalations")
    async def open_escalations(_: Reviewer) -> JSONResponse:
        async with engine.connect() as conn:
            queue = await escalation_queue.list_open_escalations(conn)
        items = [
            {
                "run_id": str(item.run_id),
                "customer": item.customer,
                "status": item.status,
                "reason": item.reason,
                "flagged_at": item.flagged_at.isoformat(),
                "order_id": item.order_id,
                "amount_minor": item.amount_minor,
                "currency": item.currency,
            }
            for item in queue
        ]
        return JSONResponse(content={"escalations": items})

    @app.post("/escalations/{run_id}/resolve")
    async def resolve(run_id: uuid.UUID, body: ResolveIn, caller: Reviewer) -> JSONResponse:
        async with engine.begin() as conn:
            now = await db_now(conn)
            ok = await escalation_queue.resolve_escalation(
                conn, run_id, reviewer=caller.user_id, note=body.note, now=now
            )
        if not ok:  # missing, already resolved, never escalated, or in flight: the same answer
            raise ApiError(404, "not_found")
        return JSONResponse(content={"status": "resolved"})

    @app.get("/runs/{run_id}/trace")
    async def run_trace(run_id: uuid.UUID, _: Reviewer) -> JSONResponse:
        """ADR-036: every step of one run, for reviewers only (it shows rule ids)."""
        async with engine.connect() as conn:
            found = await trace.run_trace(conn, run_id)
        if found is None:
            raise ApiError(404, "not_found")
        return JSONResponse(content=found)

    return app
