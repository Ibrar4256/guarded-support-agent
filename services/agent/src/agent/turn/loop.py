"""The bounded tool loop inside one turn (ADR-001, ADR-006 rule 6, ADR-022 S1 step 3, S2).

Each model response is one of:
- **no tool calls** with text: the reply;
- **read calls only**, all valid: each runs in order on a connection with the turn's timeouts
  (S3), and its result goes back only as a tool message, never as user or system text;
- **one valid write call, alone**: it leaves the loop, never runs here. ``escalate`` escalates;
  ``propose_refund`` goes to ADR-009's proposal path, unless its order isn't in this run's lookup
  log: then it's bounced back as malformed, so a model proposing from its own earlier reply looks
  the order up instead of escalating on R02 (R02 itself still runs on whatever gets past);
- **malformed** (an unknown tool, arguments that aren't a JSON object or fail validation, a
  write call mixed with other calls, tool calls cut off by the output limit, an empty reply):
  every call gets an error result and nothing in the response runs. Past ``TURN_MAX_MALFORMED``
  the run escalates.

Every provider call counts toward ``TURN_MAX_MODEL_CALLS`` (S2); past it the run escalates. A
model error ends the loop with the reply ADR-023 S1a gives it. Text that comes with tool calls is
interim: kept in this turn's transcript, never a reply.
"""

import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncEngine

from agent.core import escalations
from agent.core.replies import ReplyTemplate
from agent.db import turn_steps
from agent.db.clock import Clock
from agent.db.order_lookup import was_looked_up
from agent.db.turn_steps import StepRecord
from agent.llm.errors import ContextTooLong, InputRejected, ModelError, RequestTooLarge
from agent.llm.types import ChatModel, FinishReason, ModelResponse, Purpose, ToolCall
from agent.tools.contract import ToolArgs, ToolContext, canonical
from agent.turn.finish import TryAgainCause
from agent.turn.progress import Progress, TurnProgress, no_progress, report
from agent.turn.settings import TurnSettings
from agent.turn.start import TurnIds
from agent.turn.toolconn import tool_connection
from agent.turn.tools import (
    LOOKUP_ORDER,
    READ_TOOLS,
    SEARCH_KB,
    WRITE_TOOLS,
    EscalateArgs,
    ProposeRefundArgs,
    ReadTool,
    WriteTool,
)

logger = logging.getLogger(__name__)

StepSink = Callable[[list[StepRecord]], Awaitable[None]]


async def no_steps(_: list[StepRecord]) -> None:
    """The default sink: tests and callers that don't trace record nothing."""


# What the chat stream shows before a read tool runs (ADR-031); a tool not listed shows nothing.
READ_PROGRESS = {
    LOOKUP_ORDER: TurnProgress.LOOKING_UP_ORDER,
    SEARCH_KB: TurnProgress.SEARCHING_KB,
}

CONTEXT_TOO_LONG_ALERT = "turn_context_too_long"
REQUEST_TOO_LARGE_ALERT = "turn_request_too_large"
INPUT_REJECTED_ALERT = "turn_input_rejected"
EMPTY_REPLY_NOTE = (
    "[automated] Your last response was empty. Reply to the customer, or call a tool."
)
NOT_ALONE = "propose_refund and escalate must be the only tool call in their response"
NOT_LOOKED_UP = "look up the order in this conversation before proposing a refund"
EMPTY_REPLY = "empty reply"


@dataclass(frozen=True)
class Reply:
    text: str


@dataclass(frozen=True)
class Wait:
    template: ReplyTemplate
    cause: TryAgainCause | None
    alert: str | None = None


@dataclass(frozen=True)
class Escalate:
    reason: str


@dataclass(frozen=True)
class Propose:
    """One valid ``propose_refund`` on an order this run looked up: ADR-009 takes it from here."""

    args: ProposeRefundArgs


LoopOutcome = Reply | Wait | Escalate | Propose

PROVIDER_FAILURE = Wait(ReplyTemplate.TRY_AGAIN, TryAgainCause.PROVIDER)


class Malformed(Exception):
    pass


@dataclass(frozen=True)
class LoopContext:
    engine: AsyncEngine
    settings: TurnSettings
    ids: TurnIds
    user: str
    model: ChatModel
    deadline: float
    monotonic: Callable[[], float]
    clock: Clock
    nonce: str  # the turn's fence nonce: the prompt's and every tool result's (ADR-022 Part 3)
    progress: Progress = no_progress
    # ADR-036: where each tool step is recorded; best-effort, never fails the turn.
    steps: StepSink = field(default=no_steps)


def outcome_for(error: ModelError) -> Wait:
    """ADR-023 S1a. ``InvalidRequest`` pages through the provider pool; here it's a try-again."""
    if isinstance(error, InputRejected):
        return Wait(ReplyTemplate.REPHRASE, None, INPUT_REJECTED_ALERT)
    if isinstance(error, RequestTooLarge):
        return Wait(ReplyTemplate.TRY_AGAIN, TryAgainCause.PROVIDER, REQUEST_TOO_LARGE_ALERT)
    if isinstance(error, ContextTooLong):
        return Wait(ReplyTemplate.TRY_AGAIN, TryAgainCause.PROVIDER, CONTEXT_TOO_LONG_ALERT)
    return PROVIDER_FAILURE


@dataclass(frozen=True)
class WriteCall:
    call: ToolCall
    tool: WriteTool
    args: ToolArgs


ReadCalls = list[tuple[ToolCall, ReadTool, ToolArgs]]


def parse_calls(response: ModelResponse) -> ReadCalls | WriteCall:
    """The response's calls, validated: read calls, or one write call alone. ``Malformed``
    names the first problem."""
    if response.finish_reason is FinishReason.LENGTH:
        raise Malformed("the response was cut off by the output limit")
    if len(response.tool_calls) > 1 and any(c.name in WRITE_TOOLS for c in response.tool_calls):
        raise Malformed(NOT_ALONE)
    parsed = []
    for call in response.tool_calls:
        tool = READ_TOOLS.get(call.name) or WRITE_TOOLS.get(call.name)
        if tool is None:
            raise Malformed(f"unknown tool {call.name!r}")
        args = validate_arguments(call, tool.args)
        if isinstance(tool, WriteTool):
            return WriteCall(call, tool, args)
        parsed.append((call, tool, args))
    return parsed


def validate_arguments(call: ToolCall, model: type[ToolArgs]) -> ToolArgs:
    try:
        raw = json.loads(call.arguments)
    except json.JSONDecodeError as exc:
        raise Malformed(f"{call.name}: arguments are not valid JSON") from exc
    if not isinstance(raw, dict):
        raise Malformed(f"{call.name}: arguments must be a JSON object")
    try:
        return model.model_validate(raw)
    except ValidationError as exc:
        fields = ", ".join(".".join(map(str, e["loc"])) or "arguments" for e in exc.errors())
        raise Malformed(f"{call.name}: invalid arguments ({fields})") from exc


def assistant_message(response: ModelResponse) -> dict[str, Any]:
    return {
        "role": "assistant",
        # A string even when empty: Cloudflare refuses null content (captured 400).
        "content": response.text,
        "tool_calls": [wire_call(call) for call in response.tool_calls],
    }


def wire_call(call: ToolCall) -> dict[str, Any]:
    """A tool call as sent back to the provider, with any data it asked to get back."""
    wired: dict[str, Any] = {
        "id": call.id,
        "type": "function",
        "function": {"name": call.name, "arguments": call.arguments},
    }
    if call.extra_content is not None:
        wired["extra_content"] = json.loads(call.extra_content)
    return wired


def tool_message(call: ToolCall, content: str) -> dict[str, Any]:
    return {"role": "tool", "tool_call_id": call.id, "content": content}


async def run_read_tool(ctx: LoopContext, tool: ReadTool, args: ToolArgs) -> str:
    if (state := READ_PROGRESS.get(tool.name)) is not None:
        report(ctx.progress, state)
    async with tool_connection(ctx.engine, ctx.settings) as conn:
        tool_ctx = ToolContext(
            session_user=ctx.user,
            conversation_id=ctx.ids.conversation_id,
            turn_id=ctx.ids.turn_id,
            run_id=ctx.ids.run_id,
            conn=conn,
            clock=ctx.clock,
            nonce=ctx.nonce,
        )
        return await tool.run(tool_ctx, args)


async def order_looked_up(ctx: LoopContext, order_id: str) -> bool:
    async with tool_connection(ctx.engine, ctx.settings) as conn, conn.begin():
        return await was_looked_up(conn, ctx.ids.run_id, order_id)


async def leave_with(ctx: LoopContext, write: WriteCall) -> LoopOutcome:
    """A valid write call alone ends the loop; the model is never called again."""
    if isinstance(write.args, ProposeRefundArgs):
        if not await order_looked_up(ctx, write.args.order_id):
            raise Malformed(NOT_LOOKED_UP)
        return Propose(write.args)
    if isinstance(write.args, EscalateArgs):
        return Escalate(escalations.escalate_tool(write.args.reason_code))
    raise TypeError(f"no handler for write tool {write.tool.name}")


def _step(
    ctx: LoopContext,
    step: int,
    index: int,
    tool: str,
    arguments: dict[str, Any] | None,
    kind: str,
    size: int | None = None,
) -> StepRecord:
    ids = ctx.ids
    return StepRecord(
        ids.conversation_id, ids.run_id, ids.turn_id, step, index, tool, arguments, kind, size
    )


def write_step(ctx: LoopContext, step: int, write: WriteCall, outcome: LoopOutcome) -> StepRecord:
    """A write call is always alone in its response (``parse_calls``), so its index is 0."""
    kind = turn_steps.PROPOSAL if isinstance(outcome, Propose) else turn_steps.ESCALATION
    return _step(ctx, step, 0, write.tool.name, write.args.model_dump(mode="json"), kind)


def malformed_steps(ctx: LoopContext, step: int, response: ModelResponse) -> list[StepRecord]:
    """A malformed response's calls, by name only: their arguments are unvalidated output."""
    return [
        _step(ctx, step, index, call.name, None, turn_steps.MALFORMED)
        for index, call in enumerate(response.tool_calls)
    ]


def turn_tools() -> list[dict[str, Any]]:
    """The tool schemas every model call of the turn offers, in this order."""
    tools = [tool.schema() for tool in READ_TOOLS.values()]
    return tools + [tool.schema() for tool in WRITE_TOOLS.values()]


async def run_loop(ctx: LoopContext, messages: list[dict[str, Any]]) -> LoopOutcome:
    tools = turn_tools()
    malformed = 0
    for step in range(1, ctx.settings.max_model_calls + 1):
        if ctx.deadline - ctx.monotonic() <= 0:
            return PROVIDER_FAILURE
        report(ctx.progress, TurnProgress.THINKING)
        try:
            response = await ctx.model.complete(
                messages, tools, deadline=ctx.deadline, purpose=Purpose.TURN
            )
        except ModelError as error:
            logger.warning("turn %s: model call failed: %s", ctx.ids.turn_id, type(error).__name__)
            return outcome_for(error)
        try:
            if not response.tool_calls:
                if not response.text.strip():
                    raise Malformed(EMPTY_REPLY)
                if response.finish_reason is FinishReason.LENGTH:
                    logger.info("turn %s: reply truncated by the output limit", ctx.ids.turn_id)
                return Reply(response.text)
            calls = parse_calls(response)
            if isinstance(calls, WriteCall):
                outcome = await leave_with(ctx, calls)
                await ctx.steps([write_step(ctx, step, calls, outcome)])
                return outcome
        except Malformed as problem:
            await ctx.steps(malformed_steps(ctx, step, response))
            malformed += 1
            logger.info("turn %s: malformed response %d: %s", ctx.ids.turn_id, malformed, problem)
            if malformed > ctx.settings.max_malformed:
                return Escalate(escalations.MALFORMED_BUDGET)
            messages.extend(correction(response, str(problem)))
            continue
        messages.append(assistant_message(response))
        records = []
        for index, (call, tool, args) in enumerate(calls):
            result = await run_read_tool(ctx, tool, args)
            messages.append(tool_message(call, result))
            records.append(
                _step(
                    ctx,
                    step,
                    index,
                    tool.name,
                    args.model_dump(mode="json"),
                    turn_steps.result_kind(result),
                    len(result.encode("utf-8")),
                )
            )
        await ctx.steps(records)
    return Escalate(escalations.STEP_BUDGET)


def correction(response: ModelResponse, problem: str) -> list[dict[str, Any]]:
    """What the model sees after a malformed response: every call answered, nothing run."""
    if not response.tool_calls:
        return [{"role": "system", "content": EMPTY_REPLY_NOTE}]
    error = canonical({"error": "not_run", "message": f"Nothing in that response ran: {problem}."})
    return [
        assistant_message(response),
        *(tool_message(call, error) for call in response.tool_calls),
    ]
