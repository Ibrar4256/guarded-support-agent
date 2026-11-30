"""The chat API's settings (ADR-031), from the environment, refused at startup when wrong."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from urllib.parse import urlsplit

from agent.envvars import required, seconds

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
MAX_LEEWAY = timedelta(seconds=60)


class ApiSettingsError(RuntimeError):
    pass


@dataclass(frozen=True)
class ApiSettings:
    jwks_url: str  # the Clerk instance's public signing keys
    allowed_azp: frozenset[str]  # our frontend origins (ADR-003: `azp` must be checked)
    role_claim: str  # the session token's custom claim holding the role
    token_leeway: timedelta  # clock skew allowed on `exp` and `nbf`
    jwks_refresh: timedelta  # keys are refetched at most this often
    jwks_timeout: timedelta

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "ApiSettings":
        error = ApiSettingsError
        settings = cls(
            jwks_url=_jwks_url(required(environ, "API_JWKS_URL", error)),
            allowed_azp=_origins(required(environ, "API_ALLOWED_AZP", error)),
            role_claim=required(environ, "API_ROLE_CLAIM", error),
            token_leeway=seconds(environ, "API_TOKEN_LEEWAY_SECONDS", error),
            jwks_refresh=seconds(environ, "API_JWKS_REFRESH_SECONDS", error),
            jwks_timeout=seconds(environ, "API_JWKS_TIMEOUT_SECONDS", error),
        )
        if not timedelta(0) <= settings.token_leeway <= MAX_LEEWAY:
            raise error("API_TOKEN_LEEWAY_SECONDS must be between 0 and 60")
        for name, value in (
            ("API_JWKS_REFRESH_SECONDS", settings.jwks_refresh),
            ("API_JWKS_TIMEOUT_SECONDS", settings.jwks_timeout),
        ):
            if value <= timedelta(0):
                raise error(f"{name} must be positive")
        return settings


def _jwks_url(url: str) -> str:
    """Keys fetched over plain HTTP could be swapped in transit; only a local test server may."""
    parts = urlsplit(url)
    if parts.scheme != "https" and not (parts.scheme == "http" and parts.hostname in LOCAL_HOSTS):
        raise ApiSettingsError("API_JWKS_URL must use https (http only for localhost)")
    return url


def _origins(raw: str) -> frozenset[str]:
    origins = frozenset(item.strip() for item in raw.split(",") if item.strip())
    if not origins:
        raise ApiSettingsError("API_ALLOWED_AZP names no origin")
    for origin in origins:
        parts = urlsplit(origin)
        if parts.scheme not in ("https", "http") or not parts.hostname:
            raise ApiSettingsError(
                f"API_ALLOWED_AZP entries must be origins like https://app.example.com, "
                f"got {origin!r}"
            )
    return origins
