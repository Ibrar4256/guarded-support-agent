"""Reading typed settings from the environment. Every reader names the variable in its error,
so a refused startup says exactly what to fix."""

from collections.abc import Iterable, Mapping
from datetime import timedelta
from typing import Any

PREPARE_THRESHOLD = "AGENT_DB_PREPARE_THRESHOLD"
PREPARE_OFF = "off"


def required(environ: Mapping[str, str], name: str, error: type[Exception]) -> str:
    value = environ.get(name, "")
    if not value:
        raise error(f"{name} is not set")
    return value


def seconds(environ: Mapping[str, str], name: str, error: type[Exception]) -> timedelta:
    raw = required(environ, name, error)
    try:
        return timedelta(seconds=float(raw))
    except ValueError as exc:
        raise error(f"{name} must be a number of seconds, got {raw!r}") from exc


def count(environ: Mapping[str, str], name: str, error: type[Exception]) -> int:
    raw = required(environ, name, error)
    try:
        return int(raw)
    except ValueError as exc:
        raise error(f"{name} must be a whole number, got {raw!r}") from exc


def provider_tokens(
    environ: Mapping[str, str], name: str, error: type[Exception], providers: Iterable[str]
) -> dict[str, int]:
    """``provider:tokens,...``: known providers, each at most once, tokens a non-negative
    integer."""
    known = set(providers)
    found: dict[str, int] = {}
    raw = required(environ, name, error)
    for item in raw.split(","):
        provider, sep, tokens = item.strip().partition(":")
        if not sep or provider not in known:
            raise error(f"{name}: {item.strip()!r} is not known_provider:tokens")
        if provider in found:
            raise error(f"{name}: {provider} is listed twice")
        if not tokens.isdigit():
            raise error(f"{name}: {provider}'s tokens must be a whole number")
        found[provider] = int(tokens)
    return found


def db_connect_args(environ: Mapping[str, str], error: type[Exception]) -> dict[str, Any]:
    """psycopg's ``prepare_threshold`` (ADR-005: a config value, because PgBouncer in transaction
    mode breaks prepared statements). Empty: the driver's default."""
    raw = environ.get(PREPARE_THRESHOLD, "")
    if not raw:
        return {}
    if raw == PREPARE_OFF:
        return {"prepare_threshold": None}
    try:
        return {"prepare_threshold": int(raw)}
    except ValueError as exc:
        raise error(
            f"{PREPARE_THRESHOLD} must be a whole number or '{PREPARE_OFF}', got {raw!r}"
        ) from exc
