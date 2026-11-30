"""The chat API's settings (ADR-031), read from the environment and refused at startup when
wrong, naming the variable."""

import re
from datetime import timedelta
from pathlib import Path

import pytest

from agent.api.settings import ApiSettings, ApiSettingsError, StreamSettings

VALID = {
    "API_HOST": "127.0.0.1",
    "API_PORT": "8100",
    "API_DB_POOL_SIZE": "10",
    "API_JWKS_URL": "https://clerk.example.test/.well-known/jwks.json",
    "API_ALLOWED_AZP": "https://app.example.test, https://staging.example.test",
    "API_ROLE_CLAIM": "role",
    "API_TOKEN_LEEWAY_SECONDS": "5",
    "API_JWKS_REFRESH_SECONDS": "300",
    "API_JWKS_TIMEOUT_SECONDS": "3",
    "CHAT_STREAM_POLL_SECONDS": "2",
    "CHAT_STREAM_MAX_SECONDS": "300",
    "CHAT_STREAM_KEEPALIVE_SECONDS": "15",
    "CHAT_STREAM_BATCH": "100",
}


def test_valid_settings_are_read() -> None:
    settings = ApiSettings.from_env(VALID)
    assert (settings.host, settings.port) == ("127.0.0.1", 8100)
    assert settings.jwks_url == VALID["API_JWKS_URL"]
    assert settings.allowed_azp == frozenset(
        {"https://app.example.test", "https://staging.example.test"}
    )
    assert settings.role_claim == "role"
    assert settings.token_leeway == timedelta(seconds=5)
    assert settings.jwks_refresh == timedelta(seconds=300)
    assert settings.jwks_timeout == timedelta(seconds=3)
    assert settings.stream == StreamSettings(
        poll=timedelta(seconds=2),
        max_lifetime=timedelta(seconds=300),
        keepalive=timedelta(seconds=15),
        batch=100,
    )


def test_a_local_key_set_over_plain_http_is_allowed() -> None:
    for url in ("http://localhost:8080/jwks.json", "http://127.0.0.1/jwks.json"):
        assert ApiSettings.from_env({**VALID, "API_JWKS_URL": url}).jwks_url == url


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"API_JWKS_URL": ""}, "API_JWKS_URL is not set"),
        ({"API_HOST": ""}, "API_HOST is not set"),
        ({"API_PORT": "0"}, "API_PORT must be between 1 and 65535"),
        ({"API_PORT": "70000"}, "API_PORT must be between 1 and 65535"),
        ({"API_PORT": "http"}, "API_PORT must be a whole number"),
        ({"API_DB_POOL_SIZE": "2"}, "API_DB_POOL_SIZE must be at least 3"),
        ({"API_JWKS_URL": "http://clerk.example.test/jwks.json"}, "API_JWKS_URL must use https"),
        ({"API_JWKS_URL": "ftp://clerk.example.test/jwks.json"}, "API_JWKS_URL must use https"),
        ({"API_ALLOWED_AZP": ""}, "API_ALLOWED_AZP is not set"),
        ({"API_ALLOWED_AZP": " , "}, "API_ALLOWED_AZP names no origin"),
        ({"API_ALLOWED_AZP": "*"}, "API_ALLOWED_AZP entries must be origins"),
        ({"API_ALLOWED_AZP": "app.example.test"}, "API_ALLOWED_AZP entries must be origins"),
        ({"API_ROLE_CLAIM": ""}, "API_ROLE_CLAIM is not set"),
        ({"API_TOKEN_LEEWAY_SECONDS": "-1"}, "API_TOKEN_LEEWAY_SECONDS must be between 0 and 60"),
        ({"API_TOKEN_LEEWAY_SECONDS": "61"}, "API_TOKEN_LEEWAY_SECONDS must be between 0 and 60"),
        ({"API_JWKS_REFRESH_SECONDS": "0"}, "API_JWKS_REFRESH_SECONDS must be positive"),
        ({"API_JWKS_TIMEOUT_SECONDS": "0"}, "API_JWKS_TIMEOUT_SECONDS must be positive"),
        ({"API_JWKS_TIMEOUT_SECONDS": "x"}, "API_JWKS_TIMEOUT_SECONDS must be a number"),
        ({"CHAT_STREAM_POLL_SECONDS": "0"}, "CHAT_STREAM_POLL_SECONDS must be positive"),
        ({"CHAT_STREAM_KEEPALIVE_SECONDS": "0"}, "CHAT_STREAM_KEEPALIVE_SECONDS must be positive"),
        ({"CHAT_STREAM_MAX_SECONDS": "2"}, "CHAT_STREAM_MAX_SECONDS must be longer"),
        ({"CHAT_STREAM_BATCH": "0"}, "CHAT_STREAM_BATCH must be at least 1"),
    ],
)
def test_wrong_settings_are_refused_naming_the_variable(
    changes: dict[str, str], message: str
) -> None:
    with pytest.raises(ApiSettingsError, match=message):
        ApiSettings.from_env({**VALID, **changes})


ENV_EXAMPLE = Path(__file__).parents[4] / ".env.example"


def test_the_documented_example_settings_start() -> None:
    pairs = (
        re.match(r"^((?:API|CHAT_STREAM)_[A-Z_0-9]+)=(.*)$", line)
        for line in ENV_EXAMPLE.read_text().splitlines()
    )
    example = {m[1]: m[2] for m in pairs if m}
    assert set(example) == set(VALID)
    ApiSettings.from_env(example)
