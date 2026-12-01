"""``python -m agent.api``: the chat API as production runs it (ADR-031).

Everything comes from the environment and is checked before the server starts: the API's own
settings, the turn's, the models' (with ADR-025's startup checks, which refuse an unverified
model in production), the policy, the prices. Any wrong setting refuses to start with a message
naming it. Nothing here calls the network: Clerk's keys are fetched on the first request.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field

import httpx
import uvicorn
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import create_async_engine

from agent import envvars
from agent.alerts import LogAlerter
from agent.api.app import create_app
from agent.api.auth import HttpKeys, TokenVerifier
from agent.api.settings import ApiSettings, ApiSettingsError
from agent.core.policy import ConfigError
from agent.db.llm_calls import DbCallRecorder
from agent.llm.pool import build_pool
from agent.llm.prices import PriceTable, PriceTableError
from agent.llm.settings import LLMSettings, LLMSettingsError
from agent.policy_settings import PolicySettingsError, policy_config_from_env
from agent.turn.model_checks import ModelCheckError, startup_checks
from agent.turn.run import TurnDeps
from agent.turn.settings import TurnSettings, TurnSettingsError

logger = logging.getLogger("agent.api")

EXIT_OK = 0
EXIT_CONFIG = 2
DB_URL = "AGENT_DB_RUNTIME_URL"
ALERT_RATE_LIMIT = "ALERT_RATE_LIMIT_SECONDS"

# Every way a configuration can be refused: the process exits with a message, not a traceback.
CONFIG_ERRORS: tuple[type[Exception], ...] = (
    ApiSettingsError,
    TurnSettingsError,
    LLMSettingsError,
    ModelCheckError,
    PolicySettingsError,
    ConfigError,
    PriceTableError,
)


@dataclass
class Assembled:
    app: FastAPI
    host: str
    port: int
    closers: list[Callable[[], Awaitable[None]]] = field(default_factory=list)


def assemble(environ: Mapping[str, str]) -> Assembled:
    api = ApiSettings.from_env(environ)
    llm = LLMSettings.from_env(environ)
    turn = TurnSettings.from_env(environ)
    turn.check_against(llm)
    startup_checks(environ, llm, turn)
    alerter = LogAlerter(envvars.seconds(environ, ALERT_RATE_LIMIT, ApiSettingsError))
    policy = policy_config_from_env(environ)
    prices = PriceTable.load()
    engine = create_async_engine(
        envvars.required(environ, DB_URL, ApiSettingsError),
        pool_size=api.db_pool_size,
        max_overflow=0,
        # Waiting for a pooled connection is bounded like any other database wait.
        pool_timeout=turn.statement_timeout.total_seconds(),
        connect_args=envvars.db_connect_args(environ, ApiSettingsError),
    )
    deps = TurnDeps(
        engine=engine,
        settings=turn,
        pool=build_pool(llm, alerter=alerter),
        record=DbCallRecorder(
            engine, statement_timeout=turn.statement_timeout, lock_timeout=turn.lock_timeout
        ),
        prices=prices,
        alerter=alerter,
        policy=policy,
    )
    http = httpx.AsyncClient()
    keys = HttpKeys(api.jwks_url, timeout=api.jwks_timeout, refresh=api.jwks_refresh, client=http)
    verifier = TokenVerifier(
        keys, allowed_azp=api.allowed_azp, role_claim=api.role_claim, leeway=api.token_leeway
    )
    app = create_app(
        engine=engine,
        verifier=verifier,
        turn_deps=deps,
        stream=api.stream,
        allowed_origins=api.allowed_azp,
    )
    closers: list[Callable[[], Awaitable[None]]] = [http.aclose, engine.dispose]
    app.state.closers.extend(closers)
    return Assembled(app, api.host, api.port, closers)


def run_server(assembled: Assembled) -> None:
    server = uvicorn.Server(
        uvicorn.Config(
            assembled.app, host=assembled.host, port=assembled.port, lifespan="on", log_config=None
        )
    )
    asyncio.run(server.serve())


def main(environ: Mapping[str, str], serve: Callable[[Assembled], None] = run_server) -> int:
    """``serve`` runs the assembled API until it stops; tests that expect a refusal pass one
    that fails at once, so a regression fails fast instead of serving forever."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    try:
        assembled = assemble(environ)
    except CONFIG_ERRORS as exc:
        logger.error("refusing to start: %s", exc)
        return EXIT_CONFIG
    serve(assembled)
    logger.info("chat API stopped")
    return EXIT_OK
