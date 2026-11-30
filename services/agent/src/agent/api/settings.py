"""The chat API's settings (ADR-031), from the environment, refused at startup when wrong."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from urllib.parse import urlsplit

from agent.envvars import count, required, seconds

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
MAX_LEEWAY = timedelta(seconds=60)
MAX_PORT = 65535
MIN_POOL_SIZE = 3  # a turn's lease heartbeat, its work and a tool call


class ApiSettingsError(RuntimeError):
    pass


@dataclass(frozen=True)
class StreamSettings:
    """The conversation event stream (ADR-031 Part 3)."""

    poll: timedelta  # how often an open stream reads new events
    max_lifetime: timedelta  # then it closes; the client reconnects with a fresh token
    keepalive: timedelta  # a comment after this long with nothing sent, for proxies
    batch: int  # at most this many events per read


@dataclass(frozen=True)
class ApiSettings:
    host: str
    port: int
    db_pool_size: int  # each running turn holds up to three connections
    jwks_url: str  # the Clerk instance's public signing keys
    allowed_azp: frozenset[str]  # our frontend origins (ADR-003: `azp` must be checked)
    role_claim: str  # the session token's custom claim holding the role
    token_leeway: timedelta  # clock skew allowed on `exp` and `nbf`
    jwks_refresh: timedelta  # keys are refetched at most this often
    jwks_timeout: timedelta
    stream: StreamSettings

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "ApiSettings":
        error = ApiSettingsError
        settings = cls(
            host=required(environ, "API_HOST", error),
            port=count(environ, "API_PORT", error),
            db_pool_size=count(environ, "API_DB_POOL_SIZE", error),
            jwks_url=_jwks_url(required(environ, "API_JWKS_URL", error)),
            allowed_azp=_origins(required(environ, "API_ALLOWED_AZP", error)),
            role_claim=required(environ, "API_ROLE_CLAIM", error),
            token_leeway=seconds(environ, "API_TOKEN_LEEWAY_SECONDS", error),
            jwks_refresh=seconds(environ, "API_JWKS_REFRESH_SECONDS", error),
            jwks_timeout=seconds(environ, "API_JWKS_TIMEOUT_SECONDS", error),
            stream=StreamSettings(
                poll=seconds(environ, "CHAT_STREAM_POLL_SECONDS", error),
                max_lifetime=seconds(environ, "CHAT_STREAM_MAX_SECONDS", error),
                keepalive=seconds(environ, "CHAT_STREAM_KEEPALIVE_SECONDS", error),
                batch=count(environ, "CHAT_STREAM_BATCH", error),
            ),
        )
        if settings.db_pool_size < MIN_POOL_SIZE:
            raise error(f"API_DB_POOL_SIZE must be at least {MIN_POOL_SIZE}: a turn holds three")
        if not 1 <= settings.port <= MAX_PORT:
            raise error("API_PORT must be between 1 and 65535")
        if not timedelta(0) <= settings.token_leeway <= MAX_LEEWAY:
            raise error("API_TOKEN_LEEWAY_SECONDS must be between 0 and 60")
        for name, value in (
            ("API_JWKS_REFRESH_SECONDS", settings.jwks_refresh),
            ("API_JWKS_TIMEOUT_SECONDS", settings.jwks_timeout),
            ("CHAT_STREAM_POLL_SECONDS", settings.stream.poll),
            ("CHAT_STREAM_KEEPALIVE_SECONDS", settings.stream.keepalive),
        ):
            if value <= timedelta(0):
                raise error(f"{name} must be positive")
        if settings.stream.max_lifetime <= settings.stream.poll:
            raise error("CHAT_STREAM_MAX_SECONDS must be longer than CHAT_STREAM_POLL_SECONDS")
        if settings.stream.batch < 1:
            raise error("CHAT_STREAM_BATCH must be at least 1")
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
