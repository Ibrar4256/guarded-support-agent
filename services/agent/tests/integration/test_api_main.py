"""``python -m agent.api`` (ADR-031): the chat API assembled from the environment the way
production runs it, refusing to start on any wrong setting, and a shutdown that lets running
turns finish before it closes what they use."""

import asyncio
import logging
import os
import subprocess
import sys
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
import respx
import uvicorn
from agent_testing.env import example_llm_env, example_turn_env
from agent_testing.fakes import RecordingAlerter
from agent_testing.scripted_llm import ScriptedLLM, Turn
from agent_testing.tokens import AZP, ROLE_CLAIM, SigningKey
from sqlalchemy.ext.asyncio import AsyncEngine
from test_api_messages import BOUND, STREAM, Gated, stored
from turn_helpers import turn_deps
from worker_world import World

from agent.api.app import create_app
from agent.api.auth import StaticKeys, TokenVerifier
from agent.api.main import EXIT_CONFIG, Assembled, assemble, main

SERVICE_ROOT = Path(__file__).resolve().parents[2]
MODEL = "groq:openai/gpt-oss-120b"
API_ENV = {
    "API_HOST": "127.0.0.1",
    "API_PORT": "8100",
    "API_DB_POOL_SIZE": "10",
    "API_JWKS_URL": "https://clerk.example.test/.well-known/jwks.json",
    "API_ALLOWED_AZP": AZP,
    "API_ROLE_CLAIM": ROLE_CLAIM,
    "API_TOKEN_LEEWAY_SECONDS": "5",
    "API_JWKS_REFRESH_SECONDS": "300",
    "API_JWKS_TIMEOUT_SECONDS": "3",
    "CHAT_STREAM_POLL_SECONDS": "2",
    "CHAT_STREAM_MAX_SECONDS": "300",
    "CHAT_STREAM_KEEPALIVE_SECONDS": "15",
    "CHAT_STREAM_BATCH": "100",
}


def environment(**changes: str | None) -> dict[str, str]:
    env = {
        **example_turn_env(db_url=os.environ["AGENT_DB_RUNTIME_URL"]),
        **example_llm_env(turn_models=MODEL, summary_models=MODEL),
        "GROQ_API_KEY": "gsk_fake_key_for_assembly_only",
        **API_ENV,
    }
    for name, value in changes.items():
        if value is None:
            env.pop(name, None)
        else:
            env[name] = value
    return env


@respx.mock(assert_all_called=False)
async def test_the_api_assembles_from_a_complete_environment_without_any_network_call() -> None:
    """Keys are fetched on the first request, and models are only checked against committed
    files: starting can't depend on Clerk or a provider being up."""
    assembled = assemble(environment())
    try:
        assert (assembled.host, assembled.port) == ("127.0.0.1", 8100)
        paths = {getattr(route, "path", "") for route in assembled.app.routes}
        assert {"/conversations", "/conversations/{conversation_id}/messages"} <= paths
        assert respx.calls.call_count == 0
    finally:
        for close in assembled.closers:
            await close()


def must_not_serve(_: Assembled) -> None:
    raise AssertionError("the API started instead of refusing")


@pytest.mark.parametrize(
    ("changes", "named"),
    [
        ({"API_JWKS_URL": None}, "API_JWKS_URL is not set"),
        ({"API_PORT": "0"}, "API_PORT"),
        ({"TURN_DEADLINE_SECONDS": "soon"}, "TURN_DEADLINE_SECONDS"),
        ({"LLM_TURN_MODELS": ""}, "LLM_TURN_MODELS"),
        # The policy core names the field, as the worker reports it (ADR-009).
        ({"POLICY_AUTO_APPROVE_MAX_MINOR": "-5"}, "auto_approve_max_minor"),
        ({"ALERT_RATE_LIMIT_SECONDS": None}, "ALERT_RATE_LIMIT_SECONDS"),
        ({"AGENT_DB_RUNTIME_URL": None}, "AGENT_DB_RUNTIME_URL"),
    ],
)
def test_a_wrong_setting_refuses_to_start_naming_it(
    changes: dict[str, str | None], named: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.ERROR, logger="agent.api"):
        assert main(environment(**changes), serve=must_not_serve) == EXIT_CONFIG
    assert "refusing to start" in caplog.text
    assert named in caplog.text


def test_production_refuses_a_model_that_has_not_passed_its_checks(
    caplog: pytest.LogCaptureFixture,
) -> None:
    unverified = "groq:not-a-verified-model"
    env = environment(APP_ENV="production", LLM_TURN_MODELS=unverified)
    with caplog.at_level(logging.ERROR, logger="agent.api"):
        assert main(env, serve=must_not_serve) == EXIT_CONFIG
    assert "refusing to start" in caplog.text
    assert "not-a-verified-model" in caplog.text


def test_the_module_entry_point_refuses_an_empty_environment() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "agent.api"],
        cwd=SERVICE_ROOT,
        env={"PATH": os.environ["PATH"]},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == EXIT_CONFIG
    assert "refusing to start" in result.stderr


KEY = SigningKey("kid-api-main")
VERIFIER = TokenVerifier(
    StaticKeys(KEY.jwks()),
    allowed_azp=frozenset({AZP}),
    role_claim=ROLE_CLAIM,
    leeway=timedelta(seconds=5),
)


async def test_shutdown_lets_a_running_turn_finish_before_closing_what_it_uses(
    world: World, async_runtime_engine: AsyncEngine
) -> None:
    conversation = world.add_conversation()
    model = Gated(ScriptedLLM([Turn(text="Finished before shutdown.")]))
    deps = turn_deps(async_runtime_engine, model, alerter=RecordingAlerter(), records=[])
    seen_at_close: list[int] = []
    app = create_app(
        engine=async_runtime_engine,
        verifier=VERIFIER,
        turn_deps=deps,
        stream=STREAM,
        allowed_origins=frozenset({AZP}),
    )

    async def close() -> None:
        seen_at_close.append(len(app.state.turns.running))

    app.state.closers.append(close)
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", lifespan="on")
    )
    serving = asyncio.create_task(server.serve())
    async with asyncio.timeout(BOUND):
        while not server.started:
            await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    token = KEY.token(sub=world.user)
    async with (
        httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=BOUND) as http,
        http.stream(
            "POST",
            f"/conversations/{conversation}/messages",
            headers={"Authorization": f"Bearer {token}"},
            json={"text": "Hi"},
        ) as response,
    ):
        assert response.status_code == 200
        async with asyncio.timeout(BOUND):
            await model.entered.wait()
    # The client is gone and the turn is inside its model call. Stop the server, then let the
    # model answer a little later: shutdown must wait for it.
    server.should_exit = True
    opener: Callable[[], None] = model.gate.set
    asyncio.get_running_loop().call_later(0.3, opener)
    async with asyncio.timeout(BOUND):
        await serving

    assert seen_at_close == [0]  # closed only after every turn had finished
    replies = [p for _, k, p in stored(world, conversation) if k == "reply"]
    assert replies == [{"text": "Finished before shutdown."}]
    assert world.conversation(conversation).active_turn_id is None
