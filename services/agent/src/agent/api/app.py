"""The chat API's app (ADR-031): every route verifies the caller's token itself (ADR-003), and the
user is the token's ``sub``, never anything the request or the model supplies."""

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Annotated

from fastapi import Depends, FastAPI, Header, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, NonNegativeInt
from sqlalchemy.ext.asyncio import AsyncEngine

from agent.api.auth import Principal, Role, TokenVerifier, bearer_token
from agent.api.errors import HANDLERS, NO_ACCOUNT, WRONG_ROLE, ApiError
from agent.api.event_stream import stream_events
from agent.api.settings import StreamSettings
from agent.api.turn_stream import STREAM_HEADERS, TurnTasks, stream_turn, wait_until_started
from agent.db.conversations import (
    create_conversation,
    customer_exists,
    last_event_id,
    list_conversations,
)
from agent.db.turns import owns_conversation
from agent.turn.progress import TurnProgress
from agent.turn.run import TurnDeps, run_turn


class MessageIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    text: str


def create_app(
    *,
    engine: AsyncEngine,
    verifier: TokenVerifier,
    turn_deps: TurnDeps,
    stream: StreamSettings,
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
        items = [{"id": str(cid), "created_at": at.isoformat()} for cid, at in rows]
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

    return app
