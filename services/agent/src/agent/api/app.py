"""The chat API's app (ADR-031): every route verifies the caller's token itself (ADR-003), and the
user is the token's ``sub``, never anything the request or the model supplies."""

import uuid
from typing import Annotated

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncEngine

from agent.api.auth import Principal, Role, TokenVerifier, bearer_token
from agent.api.errors import HANDLERS, NO_ACCOUNT, WRONG_ROLE, ApiError
from agent.db.conversations import create_conversation, customer_exists, list_conversations


def create_app(*, engine: AsyncEngine, verifier: TokenVerifier) -> FastAPI:
    # No interactive docs or public spec: the contract is ADR-031, not a browsable surface.
    app = FastAPI(title="agent", docs_url=None, redoc_url=None, openapi_url=None)
    for error, handler in HANDLERS.items():
        app.add_exception_handler(error, handler)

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

    return app
