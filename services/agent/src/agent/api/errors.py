"""The chat API's error responses (ADR-031): a status and a short code, nothing more. A 401 is
the same bytes whatever check failed."""

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from agent.api.auth import AuthUnavailable, Forbidden, Unauthorized

WRONG_ROLE = "wrong_role"
NO_ACCOUNT = "no_account"
STALE_REVIEW = "stale_review"


class ApiError(Exception):
    def __init__(self, status: int, code: str, headers: dict[str, str] | None = None) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.headers = headers


def error_response(status: int, code: str, headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": code}, headers=headers)


async def api_error(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ApiError)
    return error_response(exc.status, exc.code, exc.headers)


async def unauthorized(_: Request, __: Exception) -> JSONResponse:
    return error_response(401, "unauthorized", {"WWW-Authenticate": "Bearer"})


async def forbidden(_: Request, __: Exception) -> JSONResponse:
    return error_response(403, WRONG_ROLE)


async def auth_unavailable(_: Request, __: Exception) -> JSONResponse:
    return error_response(503, "auth_unavailable")


async def invalid_request(_: Request, __: Exception) -> JSONResponse:
    """A body or path FastAPI couldn't validate: one code, not its detailed report."""
    return error_response(422, "invalid_request")


HANDLERS = {
    ApiError: api_error,
    Unauthorized: unauthorized,
    Forbidden: forbidden,
    AuthUnavailable: auth_unavailable,
    RequestValidationError: invalid_request,
}
