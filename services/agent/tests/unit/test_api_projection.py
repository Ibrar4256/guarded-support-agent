"""What a customer may see of a stored event (ADR-031): an allowlist per kind. Stored events also
carry what only we may see: C02's pattern ids on the customer's own message (they'd show an
attacker which phrase to change), why a reply is a try-again, the proposal's internal id. A kind
the projection doesn't know is never sent."""

from typing import Any

import pytest

from agent.api.projection import customer_view


@pytest.mark.parametrize(
    ("kind", "payload", "view"),
    [
        (
            "customer_message",
            {"text": "hi", "c02": ["C02_ROLE_MARKER"], "c02_version": "c02-v1"},
            {"text": "hi"},
        ),
        ("reply", {"text": "Happy to help."}, {"text": "Happy to help."}),
        ("reply", {"template": "try_again", "cause": "provider"}, {"template": "try_again"}),
        (
            "reply",
            {"template": "refund_issued", "order_id": "o1", "amount_minor": 100, "currency": "USD"},
            {"template": "refund_issued", "order_id": "o1", "amount_minor": 100, "currency": "USD"},
        ),
        ("pending_review", {"action_id": "act_secret"}, {}),
        ("escalated", {"template": "needs_person"}, {"template": "needs_person"}),
    ],
)
def test_each_kind_shows_only_what_the_customer_may_see(
    kind: str, payload: dict[str, Any], view: dict[str, Any]
) -> None:
    assert customer_view(kind, payload) == view


@pytest.mark.parametrize(
    ("kind", "payload"),
    [
        ("internal_note", {"text": "for operators"}),  # a kind it doesn't know
        ("reply", {}),  # neither text nor a template
        ("reply", {"cause": "provider"}),
        ("customer_message", {"c02": ["C02_ROLE_MARKER"]}),  # no text
        ("escalated", {}),
    ],
)
def test_anything_else_is_not_sent(kind: str, payload: dict[str, Any]) -> None:
    assert customer_view(kind, payload) is None
