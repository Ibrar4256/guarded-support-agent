"""What a turn reports while it runs (ADR-031 Part 1): only states the code controls, never model
text or tool arguments, so nothing the model wrote reaches the customer before the code accepts
it. The chat API streams them; everything else passes no hook. A hook that raises is logged and
ignored: a client that went away must never break the turn."""

import logging
from collections.abc import Callable
from enum import StrEnum

logger = logging.getLogger(__name__)


class TurnProgress(StrEnum):
    STARTED = "started"  # the start transaction succeeded: the message is saved
    THINKING = "thinking"  # before each model call
    LOOKING_UP_ORDER = "looking_up_order"  # before an order lookup runs
    SEARCHING_KB = "searching_kb"  # before a knowledge-base search runs (ADR-035)
    CHECKING_REFUND = "checking_refund"  # a proposal goes to the warrant and policy checks


Progress = Callable[[TurnProgress], None]


def no_progress(_: TurnProgress) -> None:
    return None


def report(progress: Progress, state: TurnProgress) -> None:
    try:
        progress(state)
    except Exception:
        logger.warning("a progress hook raised; the turn goes on", exc_info=True)
