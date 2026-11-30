"""The turn's progress hook (ADR-031 Part 1): what the chat stream may show while a turn runs.
Only states the code controls, never model text or tool arguments; a broken hook can't break
the turn; and the turn's steps and what it saves don't change."""

import dataclasses

from agent_testing.fakes import RecordingAlerter
from agent_testing.scripted_llm import ScriptedLLM, Turn, tool_call
from sqlalchemy.ext.asyncio import AsyncEngine
from turn_helpers import turn_deps
from worker_world import World

from agent.turn.progress import TurnProgress
from agent.turn.run import TurnOutcome, TurnResult, run_turn

STARTED = TurnProgress.STARTED
THINKING = TurnProgress.THINKING
LOOKING_UP = TurnProgress.LOOKING_UP_ORDER
CHECKING = TurnProgress.CHECKING_REFUND


async def turn_with_progress(
    engine: AsyncEngine, world: World, model: ScriptedLLM, message: str = "Hello"
) -> tuple[TurnResult, list[object]]:
    seen: list[object] = []
    deps = turn_deps(engine, model, alerter=RecordingAlerter(), records=[])
    deps = dataclasses.replace(deps, progress=seen.append)
    result = await run_turn(
        deps, conversation_id=world.add_conversation(), user=world.user, message=message
    )
    return result, seen


async def test_a_lookup_then_a_reply_reports_each_step_in_order(
    world: World, async_runtime_engine: AsyncEngine
) -> None:
    order = world.add_order()
    model = ScriptedLLM(
        [
            Turn(tool_calls=(tool_call("lookup_order", {"order_id": order}, "c1"),)),
            Turn(text="It was delivered three days ago."),
        ]
    )
    result, seen = await turn_with_progress(async_runtime_engine, world, model)
    assert result.outcome is TurnOutcome.REPLIED
    assert seen == [STARTED, THINKING, LOOKING_UP, THINKING]


async def test_a_proposal_reports_the_refund_check_and_never_any_model_text(
    world: World, async_runtime_engine: AsyncEngine
) -> None:
    order = world.add_order(charged_minor=2_000)
    promise = "Your refund is on its way!"
    refund = {"order_id": order, "amount_minor": 2_000, "currency": "USD"}
    model = ScriptedLLM(
        [
            Turn(tool_calls=(tool_call("lookup_order", {"order_id": order}, "c1"),)),
            Turn(
                text=promise,
                chunks=("Your refund ", "is on its way!"),
                tool_calls=(tool_call("propose_refund", refund, "c2"),),
            ),
        ]
    )
    result, seen = await turn_with_progress(
        async_runtime_engine, world, model, message=f"{order} arrived broken."
    )
    assert result.outcome is TurnOutcome.APPROVED
    assert seen == [STARTED, THINKING, LOOKING_UP, THINKING, CHECKING]
    assert all(isinstance(item, TurnProgress) for item in seen)  # no text, no arguments


async def test_a_message_answered_at_the_start_reports_only_that_it_started(
    world: World, async_runtime_engine: AsyncEngine
) -> None:
    # C01 escalates a legal threat before any model call (ADR-009).
    result, seen = await turn_with_progress(
        async_runtime_engine, world, ScriptedLLM([]), message="My lawyer will sue you."
    )
    assert result.outcome is TurnOutcome.ANSWERED_AT_START
    assert seen == [STARTED]


async def test_a_hook_that_raises_does_not_break_the_turn(
    world: World, async_runtime_engine: AsyncEngine
) -> None:
    def broken(_: TurnProgress) -> None:
        raise RuntimeError("the client went away")

    deps = turn_deps(
        async_runtime_engine,
        ScriptedLLM([Turn(text="Happy to help.")]),
        alerter=RecordingAlerter(),
        records=[],
    )
    result = await run_turn(
        dataclasses.replace(deps, progress=broken),
        conversation_id=world.add_conversation(),
        user=world.user,
        message="Hello",
    )
    assert result.outcome is TurnOutcome.REPLIED
