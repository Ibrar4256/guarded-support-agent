"""Session-token verification (ADR-003 Part 1, ADR-031).

FastAPI verifies every Clerk session token itself: RS256 against the instance's public keys,
``exp`` and ``nbf`` (both required, with a small leeway), ``azp`` against our frontend origins,
a non-empty ``sub``, and the role claim. The token comes only from an ``Authorization: Bearer``
header, never the URL, where it would end up in logs.

Every failed check raises the same ``Unauthorized``, so a 401 never tells a caller which check
failed. A verified token without a known role is ``Forbidden``: the caller is known, not
allowed. When the keys can't be fetched at all, verification is ``AuthUnavailable`` (a 503): our
outage, not the caller's bad token.
"""

import asyncio
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from typing import Any, Protocol

import httpx
import jwt

ALGORITHMS = ["RS256"]  # never taken from the token's header
REQUIRED_CLAIMS = ["exp", "nbf", "sub"]


class Role(StrEnum):
    CUSTOMER = "customer"
    REVIEWER = "reviewer"


@dataclass(frozen=True)
class Principal:
    user_id: str  # the token's `sub`: Clerk's user id, as `customers.id` stores it
    role: Role


class Unauthorized(Exception):
    def __init__(self) -> None:
        super().__init__("unauthorized")


class Forbidden(Exception):
    pass


class AuthUnavailable(Exception):
    pass


class KeySource(Protocol):
    async def key(self, kid: str) -> jwt.PyJWK | None: ...


def _key_set(data: Mapping[str, Any]) -> dict[str, jwt.PyJWK]:
    keys = jwt.PyJWKSet.from_dict(dict(data)).keys
    return {key.key_id: key for key in keys if key.key_id}


class StaticKeys:
    """A fixed key set: tests, and local development without Clerk."""

    def __init__(self, jwks: Mapping[str, Any]) -> None:
        self._keys = _key_set(jwks)

    async def key(self, kid: str) -> jwt.PyJWK | None:
        return self._keys.get(kid)


class HttpKeys:
    """The instance's JWKS, fetched lazily and cached. A cached set is refetched when it's older
    than ``refresh`` or a token names a key it doesn't hold, but never more than once per
    ``refresh``: tokens with made-up key ids can't turn into a flood of requests to Clerk. A
    failed refetch keeps serving the keys it has."""

    def __init__(
        self,
        url: str,
        *,
        timeout: timedelta,
        refresh: timedelta,
        client: httpx.AsyncClient,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._url = url
        self._timeout = timeout.total_seconds()
        self._refresh = refresh.total_seconds()
        self._client = client
        self._clock = clock
        self._keys: dict[str, jwt.PyJWK] = {}
        self._fetched_at: float | None = None
        self._lock = asyncio.Lock()

    async def key(self, kid: str) -> jwt.PyJWK | None:
        if kid in self._keys and not self._due():
            return self._keys[kid]
        async with self._lock:
            if self._due():
                await self._fetch()
        return self._keys.get(kid)

    def _due(self) -> bool:
        return self._fetched_at is None or self._clock() - self._fetched_at >= self._refresh

    async def _fetch(self) -> None:
        self._fetched_at = self._clock()  # a failure counts too: no retry storm
        try:
            response = await self._client.get(self._url, timeout=self._timeout)
            response.raise_for_status()
            self._keys = _key_set(response.json())
        except (httpx.HTTPError, ValueError, jwt.PyJWKError, jwt.PyJWKSetError) as exc:
            if not self._keys:
                raise AuthUnavailable("the signing keys couldn't be fetched") from exc


class TokenVerifier:
    def __init__(
        self,
        keys: KeySource,
        *,
        allowed_azp: frozenset[str],
        role_claim: str,
        leeway: timedelta,
    ) -> None:
        self._keys = keys
        self._allowed_azp = allowed_azp
        self._role_claim = role_claim
        self._leeway = leeway

    async def verify(self, token: str) -> Principal:
        claims = await self._verified_claims(token)
        value = claims.get(self._role_claim)
        if not isinstance(value, str) or value not in set(Role):
            raise Forbidden("the token carries no known role")
        return Principal(claims["sub"], Role(value))

    async def _verified_claims(self, token: str) -> dict[str, Any]:
        try:
            kid = jwt.get_unverified_header(token).get("kid")
        except jwt.InvalidTokenError as exc:
            raise Unauthorized() from exc
        if not isinstance(kid, str) or not kid:
            raise Unauthorized()
        key = await self._keys.key(kid)
        if key is None:
            raise Unauthorized()
        try:
            claims: dict[str, Any] = jwt.decode(
                token,
                key=key.key,
                algorithms=ALGORITHMS,
                options={"require": REQUIRED_CLAIMS, "verify_aud": False},
                leeway=self._leeway,
            )
        except jwt.InvalidTokenError as exc:
            raise Unauthorized() from exc
        sub = claims.get("sub")
        if not isinstance(sub, str) or not sub:
            raise Unauthorized()
        if claims.get("azp") not in self._allowed_azp:
            raise Unauthorized()
        return claims


def bearer_token(header: str | None) -> str:
    """The token from ``Authorization: Bearer <token>``; anything else is ``Unauthorized``."""
    scheme, _, token = (header or "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise Unauthorized()
    return token.strip()
