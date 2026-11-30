"""What a customer may see of a stored event (ADR-031): an allowlist per kind.

A stored event also carries what only we may see: C02's pattern ids on the customer's own message
(they'd show an attacker which phrase to change), why a reply is a try-again (``cause``), the
proposal's internal ``action_id``. Every stream to the customer sends events through here, and a
kind not listed is never sent: a new event kind stays private until someone decides otherwise.
"""

from collections.abc import Mapping
from typing import Any

from agent.db.proposal import PENDING_REVIEW
from agent.db.turns import CUSTOMER_MESSAGE, REPLY

ESCALATED = "escalated"
# A template reply's own fields: the refund-issued reply names the refund.
TEMPLATE_FIELDS = ("order_id", "amount_minor", "currency")


def customer_view(kind: str, payload: Mapping[str, Any]) -> dict[str, Any] | None:
    """The fields the customer may see, or None: don't send this event."""
    if kind == CUSTOMER_MESSAGE:
        return {"text": payload["text"]} if "text" in payload else None
    if kind == REPLY:
        if "text" in payload:
            return {"text": payload["text"]}
        if "template" in payload:
            fields = {name: payload[name] for name in TEMPLATE_FIELDS if name in payload}
            return {"template": payload["template"], **fields}
        return None
    if kind == PENDING_REVIEW:
        return {}
    if kind == ESCALATED:
        return {"template": payload["template"]} if "template" in payload else None
    return None
