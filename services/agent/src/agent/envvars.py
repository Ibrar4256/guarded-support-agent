"""Reading typed settings from the environment. Every reader names the variable in its error,
so a refused startup says exactly what to fix."""

from collections.abc import Mapping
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
