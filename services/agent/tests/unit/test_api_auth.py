"""Session-token verification for the chat API (ADR-003 Part 1, ADR-031): RS256 against the
configured keys, ``exp``/``nbf``, ``azp`` against an allowlist, ``sub`` and the role claim. Every
refusal is the same ``Unauthorized``, so a 401 never says which check failed."""

import time
from datetime import timedelta
from typing import Any

import httpx
import pytest
import respx
from agent_testing.tokens import AZP, ROLE_CLAIM, SigningKey, hmac_with_public_key, unsigned

from agent.api.auth import (
    AuthUnavailable,
    Forbidden,
    HttpKeys,
    Principal,
    Role,
    StaticKeys,
    TokenVerifier,
    Unauthorized,
    bearer_token,
)

LEEWAY = timedelta(seconds=5)
KEY = SigningKey("kid-1")
OTHER = SigningKey("kid-1")  # same kid, different key: a forged signature
JWKS_URL = "https://clerk.example.test/.well-known/jwks.json"


def verifier(keys: Any = None) -> TokenVerifier:
    return TokenVerifier(
        keys or StaticKeys(KEY.jwks()),
        allowed_azp=frozenset({AZP}),
        role_claim=ROLE_CLAIM,
        leeway=LEEWAY,
    )


async def test_a_valid_token_names_the_user_and_role() -> None:
    principal = await verifier().verify(KEY.token(sub="user_alice"))
    assert principal == Principal("user_alice", Role.CUSTOMER)


async def test_a_reviewer_token_has_the_reviewer_role() -> None:
    principal = await verifier().verify(KEY.token(**{ROLE_CLAIM: "reviewer"}))
    assert principal.role is Role.REVIEWER


def now() -> int:
    return int(time.time())


def good_claims() -> dict[str, Any]:
    """Every claim a valid token has, so a forged token fails on its signature alone."""
    return {
        "sub": "user_x",
        "azp": AZP,
        ROLE_CLAIM: "customer",
        "nbf": now() - 5,
        "exp": now() + 60,
    }


@pytest.mark.parametrize(
    "token",
    [
        pytest.param(lambda: KEY.token(exp=now() - 60), id="expired"),
        pytest.param(lambda: KEY.token(nbf=now() + 60), id="not yet valid"),
        pytest.param(lambda: KEY.token(exp=None), id="no exp"),
        pytest.param(lambda: KEY.token(nbf=None), id="no nbf"),
        pytest.param(lambda: KEY.token(sub=None), id="no sub"),
        pytest.param(lambda: KEY.token(sub=""), id="empty sub"),
        pytest.param(lambda: KEY.token(azp="https://evil.example.test"), id="foreign azp"),
        pytest.param(lambda: KEY.token(azp=None), id="no azp"),
        pytest.param(lambda: OTHER.token(), id="signed by another key"),
        pytest.param(lambda: KEY.token({"kid": "kid-unknown"}), id="unknown kid"),
        pytest.param(
            lambda: unsigned(good_claims(), KEY.kid),
            id="alg none",
        ),
        pytest.param(
            lambda: hmac_with_public_key(
                good_claims(),
                KEY,
            ),
            id="HS256 keyed with the public key",
        ),
        pytest.param(lambda: "not.a.token", id="malformed"),
        pytest.param(lambda: "", id="empty"),
    ],
)
async def test_every_bad_token_is_the_same_refusal(token: Any) -> None:
    with pytest.raises(Unauthorized) as refused:
        await verifier().verify(token())
    assert str(refused.value) == "unauthorized"  # never which check failed


async def test_a_token_expired_within_the_leeway_is_still_accepted() -> None:
    await verifier().verify(KEY.token(exp=now() - 2))


@pytest.mark.parametrize("role", [None, "", "admin", "Customer"])
async def test_a_verified_token_without_a_known_role_is_forbidden_not_unauthorized(
    role: str | None,
) -> None:
    with pytest.raises(Forbidden):
        await verifier().verify(KEY.token(**{ROLE_CLAIM: role}))


@pytest.mark.parametrize(
    "header",
    [None, "", "Bearer", "Bearer ", "Basic dXNlcjpwYXNz", "bearer", "Token abc"],
)
def test_only_a_bearer_header_carries_a_token(header: str | None) -> None:
    with pytest.raises(Unauthorized):
        bearer_token(header)


def test_the_bearer_scheme_is_case_insensitive_and_the_token_is_kept_whole() -> None:
    assert bearer_token("bearer abc.def.ghi") == "abc.def.ghi"
    assert bearer_token("Bearer abc.def.ghi") == "abc.def.ghi"


class Clock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


def http_keys(client: httpx.AsyncClient, clock: Clock) -> HttpKeys:
    return HttpKeys(
        JWKS_URL,
        timeout=timedelta(seconds=2),
        refresh=timedelta(seconds=300),
        client=client,
        clock=clock,
    )


@respx.mock
async def test_the_key_set_is_fetched_once_and_cached() -> None:
    route = respx.get(JWKS_URL).mock(return_value=httpx.Response(200, json=KEY.jwks()))
    async with httpx.AsyncClient() as client:
        keys = http_keys(client, Clock())
        assert await keys.key(KEY.kid) is not None
        assert await keys.key(KEY.kid) is not None
    assert route.call_count == 1


@respx.mock
async def test_an_unknown_kid_refetches_at_most_once_per_refresh_interval() -> None:
    """A flood of tokens with made-up key ids must not become a flood of requests to Clerk."""
    rotated = SigningKey("kid-2")
    route = respx.get(JWKS_URL).mock(
        side_effect=[
            httpx.Response(200, json=KEY.jwks()),
            httpx.Response(200, json={"keys": [KEY.jwk(), rotated.jwk()]}),
        ]
    )
    clock = Clock()
    async with httpx.AsyncClient() as client:
        keys = http_keys(client, clock)
        await keys.key(KEY.kid)
        assert await keys.key("kid-2") is None  # inside the interval: no second fetch
        assert route.call_count == 1
        clock.now += 300
        assert await keys.key("kid-2") is not None  # a rotated key, picked up after it
    assert route.call_count == 2


@respx.mock
async def test_with_no_keys_at_all_a_failed_fetch_is_unavailable_not_unauthorized() -> None:
    respx.get(JWKS_URL).mock(return_value=httpx.Response(503))
    async with httpx.AsyncClient() as client:
        with pytest.raises(AuthUnavailable):
            await http_keys(client, Clock()).key(KEY.kid)


@respx.mock
async def test_a_failed_refresh_keeps_serving_the_cached_keys() -> None:
    respx.get(JWKS_URL).mock(
        side_effect=[httpx.Response(200, json=KEY.jwks()), httpx.ConnectError("down")]
    )
    clock = Clock()
    async with httpx.AsyncClient() as client:
        keys = http_keys(client, clock)
        await keys.key(KEY.kid)
        clock.now += 300
        assert await keys.key(KEY.kid) is not None


@respx.mock
async def test_a_verifier_over_http_keys_accepts_a_valid_token() -> None:
    respx.get(JWKS_URL).mock(return_value=httpx.Response(200, json=KEY.jwks()))
    async with httpx.AsyncClient() as client:
        principal = await verifier(http_keys(client, Clock())).verify(KEY.token(sub="user_bob"))
    assert principal.user_id == "user_bob"
