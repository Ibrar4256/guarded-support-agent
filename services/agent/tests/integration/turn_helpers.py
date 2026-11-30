"""Turn settings shared by the turn's integration tests."""

from collections.abc import Callable
from datetime import timedelta
from typing import TYPE_CHECKING

from agent.turn.settings import TurnSettings

if TYPE_CHECKING:
    from agent_testing.fakes import RecordingAlerter
    from sqlalchemy.ext.asyncio import AsyncEngine

    from agent.core.policy import PolicyConfig
    from agent.llm.recording import CallRecord
    from agent.llm.types import ChatModel
    from agent.turn.run import TurnDeps
    from agent.turn.warrant_check import WarrantCheck

SETTINGS = TurnSettings(
    max_model_calls=6,
    max_malformed=2,
    deadline=timedelta(seconds=60),
    lease=timedelta(seconds=30),
    heartbeat=timedelta(seconds=10),
    statement_timeout=timedelta(seconds=5),
    lock_timeout=timedelta(seconds=2),
    window_messages=12,
    digest_tickets=5,
    message_max_chars=50,
    window_max_chars=24_000,
    provider_failure_alert_after=3,
    summary_trigger_messages=8,
    summary_deadline=timedelta(seconds=30),
    proposal_lock_attempts=3,
    review_deadline=timedelta(days=1),
    warrant_deadline=timedelta(seconds=8),
    messages_per_minute=100,
    messages_per_day=1000,
    user_tokens_per_day=1_000_000,
    demo_reserve_tokens={"groq": 1_000_000},
)
FAST = TurnSettings(
    **{
        **SETTINGS.__dict__,
        "lease": timedelta(seconds=0.6),
        "heartbeat": timedelta(seconds=0.05),
        "statement_timeout": timedelta(seconds=0.5),
        "lock_timeout": timedelta(seconds=0.3),
        "deadline": timedelta(seconds=1),
        "warrant_deadline": timedelta(seconds=0.5),
        "proposal_lock_attempts": 1,
    }
)


def turn_deps(
    engine: "AsyncEngine",
    model: "ChatModel",
    *,
    alerter: "RecordingAlerter",
    records: "list[CallRecord]",
    settings: TurnSettings = SETTINGS,
    monotonic: "Callable[[], float] | None" = None,
    policy: "PolicyConfig | None" = None,
    warrant: "WarrantCheck | None" = None,
) -> "TurnDeps":
    """A turn wired to one scripted model, recording calls into ``records``. The warrant check
    approves unless a test passes its own (``check_warrant`` runs the real one)."""
    import time

    from agent_testing.fakes import approving_warrant
    from worker_harness import POLICY

    from agent.llm.pool import PoolMember, ProviderPool
    from agent.llm.prices import PriceTable
    from agent.llm.types import Purpose
    from agent.turn.run import TurnDeps

    async def record(call: "CallRecord") -> None:
        records.append(call)

    clock = monotonic or time.monotonic
    pool = ProviderPool(
        {purpose: [PoolMember("scripted", "scripted-model", model)] for purpose in Purpose},
        cooldown=timedelta(seconds=900),
        alerter=alerter,
        monotonic=clock,
    )
    prices = PriceTable.parse({"version": "test", "currency": "USD", "models": {}})
    return TurnDeps(
        engine=engine,
        settings=settings,
        pool=pool,
        record=record,
        prices=prices,
        alerter=alerter,
        policy=policy or POLICY,
        monotonic=clock,
        warrant=warrant or approving_warrant,
    )
