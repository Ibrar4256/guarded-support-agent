"""Agent database schema (ADR-005, ADR-008, ADR-009) as SQLAlchemy Core tables.

Postgres enums are built from the ``agent.core`` enums, so the database and the domain
logic share one list of values. The CHECK constraints mirror
``agent.core.lifecycle.invariant_violations``; an integration test inserts every
combination and asserts the two agree.
"""

from datetime import datetime
from enum import Enum

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Computed,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Numeric,
    PrimaryKeyConstraint,
    SmallInteger,
    String,
    Table,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR, UUID

from agent.core.capacity import ApprovalSource
from agent.core.escalations import REASON_PATTERN
from agent.core.lifecycle import RefundOutcome, RunStatus
from agent.core.policy import FulfillmentStatus
from agent.llm.errors import CALL_OUTCOMES
from agent.llm.types import Purpose, UsageCompleteness

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}
metadata = MetaData(naming_convention=NAMING_CONVENTION)

PRE_SEND = "('AGENT_STEP', 'AWAIT_APPROVAL', 'APPROVED')"
UNCERTAIN = "('EXECUTING', 'NEEDS_RECONCILIATION')"
TERMINAL = "('COMPLETED', 'ESCALATED')"


def pg_enum(enum_cls: type[Enum], name: str) -> SAEnum:
    """A native Postgres enum whose labels are the Python enum's values."""
    return SAEnum(
        enum_cls,
        name=name,
        values_callable=lambda cls: [member.value for member in cls],
        validate_strings=True,
    )


run_status = pg_enum(RunStatus, "run_status")
refund_outcome = pg_enum(RefundOutcome, "refund_outcome")
approval_source = pg_enum(ApprovalSource, "approval_source")
fulfillment_status = pg_enum(FulfillmentStatus, "fulfillment_status")


def timestamp(name: str, *, nullable: bool = True) -> Column[datetime]:
    return Column(name, DateTime(timezone=True), nullable=nullable)


def created_at() -> Column[datetime]:
    return Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now())


customers = Table(
    "customers",
    metadata,
    # Lock target only (ADR-005): no code path updates this row after insert.
    Column("id", Text, primary_key=True),
    created_at(),
)

orders = Table(
    "orders",
    metadata,
    Column("id", Text, primary_key=True),
    Column("owner_user_id", Text, ForeignKey("customers.id"), nullable=False),
    Column("charged_minor", BigInteger, nullable=False),
    Column("currency", String(3), nullable=False),
    # Fulfillment status only; refund state is derived from refund history (ADR-009).
    Column("status", fulfillment_status, nullable=False),
    timestamp("delivered_at"),
    Column("chargeback_open", Boolean, nullable=False, server_default=text("false")),
    created_at(),
    CheckConstraint("charged_minor > 0", name="charged_positive"),
    CheckConstraint("status <> 'delivered' OR delivered_at IS NOT NULL", name="delivered_has_time"),
)

conversations = Table(
    "conversations",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True),
    Column("user_id", Text, ForeignKey("customers.id"), nullable=False),
    # Turn lease (ADR-008): one turn at a time per conversation.
    Column("active_turn_id", UUID(as_uuid=True)),
    timestamp("turn_expires_at"),
    created_at(),
)
Index("ix_conversations_user_id", conversations.c.user_id)

runs = Table(
    "runs",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True),
    Column("conversation_id", UUID(as_uuid=True), ForeignKey("conversations.id"), nullable=False),
    Column("user_id", Text, ForeignKey("customers.id"), nullable=False),
    Column("status", run_status, nullable=False),
    Column("refund_outcome", refund_outcome, nullable=False, server_default="none"),
    # Claiming: lease plus fencing (ADR-004 step 7).
    Column("claim_version", BigInteger, nullable=False, server_default="0"),
    Column("worker_id", Text),
    timestamp("lease_expires_at"),
    # The proposal (ADR-009: action_id assigned at proposal time).
    Column("action_id", Text),
    Column("order_id", Text, ForeignKey("orders.id")),
    Column("amount_minor", BigInteger),
    Column("currency", String(3)),
    Column("review_hash", Text),
    Column("review_revision", Integer, nullable=False, server_default="0"),
    timestamp("review_deadline"),
    # Approval (ADR-003, ADR-009).
    Column("approval_source", approval_source),
    Column("approved_by", Text),
    timestamp("approved_at"),
    # Execution (ADR-004).
    Column("idempotency_key", Text),
    Column("canonical_payload", Text),
    timestamp("first_send_started_at"),
    timestamp("last_attempt_at"),
    Column("presend_attempts", Integer, nullable=False, server_default="0"),
    # Worker (ADR-012 Part 3, ADR-014): sends made, the window snapshot taken at the first
    # send (integer ms, ADR-013), and the S12 cooldown and release streak.
    Column("send_attempts", Integer, nullable=False, server_default="0"),
    Column("send_window_ms", BigInteger),
    timestamp("claimable_after"),
    Column("release_streak", Integer, nullable=False, server_default="0"),
    # Reconciler (ADR-016 Part 2): the longest any send could take to commit (its timeout plus
    # the budget read before it), and the longest timeout, each the maximum over the sends.
    Column("in_flight_bound_ms", BigInteger),
    Column("max_client_timeout_ms", BigInteger),
    # Attention (ADR-008, ADR-009).
    timestamp("escalated_at"),
    # Why, for operators and eval judges; never shown to the customer (agent.core.escalations).
    Column("escalation_reason", Text),
    timestamp("c01_flagged_at"),
    timestamp("escalation_resolved_at"),
    Column("escalation_resolved_by", Text),
    created_at(),
    UniqueConstraint("action_id"),
    UniqueConstraint("idempotency_key"),
    CheckConstraint("amount_minor IS NULL OR amount_minor > 0", name="amount_positive"),
    CheckConstraint("presend_attempts >= 0", name="presend_attempts_non_negative"),
    # --- ADR-014 S1/S12 worker columns (not ADR-008 lifecycle invariants) ---
    CheckConstraint("send_attempts >= 0", name="send_attempts_non_negative"),
    CheckConstraint(
        "(send_window_ms IS NULL) = (first_send_started_at IS NULL)", name="window_iff_first_send"
    ),
    CheckConstraint("send_window_ms IS NULL OR send_window_ms > 0", name="window_positive"),
    CheckConstraint(
        "first_send_started_at IS NOT NULL OR send_attempts = 0", name="no_attempts_before_send"
    ),
    CheckConstraint("release_streak >= 0", name="release_streak_non_negative"),
    # --- ADR-016 S4: the bounds exist exactly when something was sent ---
    CheckConstraint(
        "(in_flight_bound_ms IS NULL) = (send_attempts = 0)", name="in_flight_bound_iff_sent"
    ),
    CheckConstraint(
        "(max_client_timeout_ms IS NULL) = (send_attempts = 0)", name="max_timeout_iff_sent"
    ),
    CheckConstraint(
        "in_flight_bound_ms IS NULL OR in_flight_bound_ms > max_client_timeout_ms",
        name="in_flight_bound_covers_timeout",
    ),
    CheckConstraint(
        "max_client_timeout_ms IS NULL OR max_client_timeout_ms > 0", name="max_timeout_positive"
    ),
    # --- ADR-008 invariants (mirrors agent.core.lifecycle.invariant_violations) ---
    CheckConstraint(
        "(refund_outcome = 'none') = (first_send_started_at IS NULL)", name="outcome_first_send"
    ),
    CheckConstraint(f"status NOT IN {PRE_SEND} OR refund_outcome = 'none'", name="pre_send_none"),
    CheckConstraint(
        f"status NOT IN {UNCERTAIN} OR refund_outcome = 'unknown'", name="uncertain_unknown"
    ),
    CheckConstraint(
        f"status NOT IN {TERMINAL} OR refund_outcome <> 'unknown'", name="terminal_not_unknown"
    ),
    CheckConstraint(f"status NOT IN {TERMINAL} OR worker_id IS NULL", name="terminal_no_claim"),
    CheckConstraint(
        "status <> 'AWAIT_APPROVAL' OR review_deadline IS NOT NULL", name="review_has_deadline"
    ),
    CheckConstraint("status <> 'ESCALATED' OR escalated_at IS NOT NULL", name="escalated_flagged"),
    # --- Escalation reasons (migration 0006; not ADR-008 lifecycle invariants) ---
    # An iff on the status alone, so it never overlaps ADR-008's escalated_flagged.
    CheckConstraint(
        "(status = 'ESCALATED') = (escalation_reason IS NOT NULL)", name="reason_iff_escalated"
    ),
    CheckConstraint(
        f"escalation_reason IS NULL OR escalation_reason ~ '{REASON_PATTERN}'",
        name="escalation_reason_format",
    ),
    # --- ADR-009 approval invariants ---
    CheckConstraint(
        "approval_source IS DISTINCT FROM 'reviewer' OR approved_by IS NOT NULL",
        name="reviewer_has_approver",
    ),
    CheckConstraint(
        "approval_source IS DISTINCT FROM 'policy' OR approved_by IS NULL",
        name="policy_has_no_approver",
    ),
    CheckConstraint("approved_by IS NULL OR approved_by <> user_id", name="no_self_approval"),
    CheckConstraint(
        f"status NOT IN ('APPROVED', {UNCERTAIN[1:-1]}) OR approved_at IS NOT NULL",
        name="approved_has_time",
    ),
    CheckConstraint(
        "refund_outcome = 'none' OR (approved_at IS NOT NULL AND approval_source IS NOT NULL)",
        name="sent_was_approved",
    ),
)

# ADR-009: at most one unfinished run per conversation.
Index(
    "uq_runs_one_unfinished_per_conversation",
    runs.c.conversation_id,
    unique=True,
    postgresql_where=text(f"status NOT IN {TERMINAL}"),
)
# ADR-005: capacity query inside the customer lock stays an index scan.
Index(
    "ix_runs_capacity",
    runs.c.user_id,
    runs.c.first_send_started_at,
    postgresql_where=text("refund_outcome IN ('unknown', 'confirmed')"),
)
# ADR-009: R11 (per customer) and R13 (system-wide) policy-approved totals.
Index(
    "ix_runs_policy_approved_by_user",
    runs.c.user_id,
    runs.c.approved_at,
    postgresql_where=text("approval_source = 'policy'"),
)
Index(
    "ix_runs_policy_approved_global",
    runs.c.approved_at,
    postgresql_where=text("approval_source = 'policy'"),
)
# ADR-014 S13: the claim subselect scans only claimable runs, however many have finished.
Index(
    "ix_runs_claimable",
    runs.c.approved_at,
    postgresql_where=text("status IN ('APPROVED', 'EXECUTING')"),
)
# R12 and pending exposure look up actions by order.
Index("ix_runs_order_id", runs.c.order_id)

run_order_lookups = Table(
    "run_order_lookups",
    metadata,
    Column("run_id", UUID(as_uuid=True), ForeignKey("runs.id"), nullable=False),
    Column("order_id", Text, ForeignKey("orders.id"), nullable=False),
    Column("looked_up_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    PrimaryKeyConstraint("run_id", "order_id"),
)

events = Table(
    "events",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("conversation_id", UUID(as_uuid=True), ForeignKey("conversations.id"), nullable=False),
    Column("run_id", UUID(as_uuid=True), ForeignKey("runs.id")),
    Column("kind", Text, nullable=False),
    Column("payload", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    created_at(),
)
Index("ix_events_conversation_id_id", events.c.conversation_id, events.c.id)

conversation_summaries = Table(
    "conversation_summaries",
    metadata,
    # The rolling summary (ADR-002, ADR-022 Part 1, S6). Append-only: the runtime role gets
    # INSERT and SELECT only. Readers use the row covering the latest event, never the newest
    # insert, so a late summary of older events can't replace a newer one.
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("conversation_id", UUID(as_uuid=True), ForeignKey("conversations.id"), nullable=False),
    Column("covers_through_event_id", BigInteger, ForeignKey("events.id"), nullable=False),
    Column("summary", Text, nullable=False),
    Column("prompt_version", Text, nullable=False),
    Column("provider", Text, nullable=False),
    Column("model", Text, nullable=False),
    created_at(),
    CheckConstraint("length(summary) > 0", name="summary_not_empty"),
)
Index(
    "ix_conversation_summaries_conversation_id_covers",
    conversation_summaries.c.conversation_id,
    conversation_summaries.c.covers_through_event_id,
)

DECISION_STAGES = (
    "proposal",
    "presend",
    "reviewer_approve",
    "reviewer_decline",
    "review_expiry",
    "escalation_resolution",
    "conversation_escalation",
    "breaker_trip",
    "breaker_reset",
    "kill_switch",
)

decisions = Table(
    "decisions",
    metadata,
    # Append-only: the runtime role gets INSERT and SELECT only (ADR-009).
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("run_id", UUID(as_uuid=True), ForeignKey("runs.id")),
    Column("action_id", Text),
    Column("stage", Text, nullable=False),
    Column("outcome", Text, nullable=False),
    Column("rule_ids", ARRAY(Text), nullable=False, server_default=text("'{}'::text[]")),
    Column("policy_version", Text, nullable=False),
    Column("config_snapshot", JSONB, nullable=False),
    Column("input_snapshot", JSONB, nullable=False),
    Column("review_hash", Text),
    Column("trace_id", Text),
    Column("decided_by", Text, nullable=False),
    Column("decided_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint(
        "stage IN (" + ", ".join(f"'{s}'" for s in DECISION_STAGES) + ")", name="known_stage"
    ),
)
Index("ix_decisions_run_id", decisions.c.run_id)
Index("ix_decisions_decided_at", decisions.c.decided_at)

llm_calls = Table(
    "llm_calls",
    metadata,
    # One row per model call, success or failure (ADR-023 Part 4). Append-only: the runtime role
    # gets INSERT and SELECT only. No foreign keys on purpose: a key check would lock the run or
    # conversation row, and telemetry must never wait on (or block) a turn or a worker.
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("conversation_id", UUID(as_uuid=True)),
    Column("run_id", UUID(as_uuid=True)),
    Column("turn_id", UUID(as_uuid=True)),
    Column("step", Integer),
    Column("purpose", Text, nullable=False),
    Column("provider", Text, nullable=False),
    Column("model", Text, nullable=False),
    Column("attempts", Integer, nullable=False),
    Column("outcome", Text, nullable=False),
    Column("input_tokens", Integer),
    Column("output_tokens", Integer),
    Column("usage_completeness", Text, nullable=False),
    Column("prompt_chars", Integer, nullable=False),
    Column("output_chars", Integer, nullable=False),
    Column("first_token_ms", Integer),
    Column("latency_ms", Integer, nullable=False),
    # List price in USD; NULL when the model is unpriced or the call uncounted, never zero.
    Column("cost_usd", Numeric(14, 8)),
    Column("price_version", Text),
    created_at(),
    CheckConstraint(
        "purpose IN (" + ", ".join(f"'{p}'" for p in Purpose) + ")", name="known_purpose"
    ),
    CheckConstraint(
        "outcome IN (" + ", ".join(f"'{o}'" for o in CALL_OUTCOMES) + ")", name="known_outcome"
    ),
    CheckConstraint(
        "usage_completeness IN (" + ", ".join(f"'{c}'" for c in UsageCompleteness) + ")",
        name="known_completeness",
    ),
    CheckConstraint(
        "(input_tokens IS NULL) = (usage_completeness = 'none') "
        "AND (output_tokens IS NULL) = (usage_completeness = 'none')",
        name="tokens_iff_counted",
    ),
    CheckConstraint("cost_usd IS NULL OR input_tokens IS NOT NULL", name="cost_needs_tokens"),
    CheckConstraint("(cost_usd IS NULL) = (price_version IS NULL)", name="cost_has_version"),
    CheckConstraint("attempts >= 1", name="attempts_positive"),
    CheckConstraint(
        "input_tokens >= 0 AND output_tokens >= 0 AND prompt_chars >= 0 AND output_chars >= 0 "
        "AND latency_ms >= 0 AND (first_token_ms IS NULL OR first_token_ms >= 0) "
        "AND (cost_usd IS NULL OR cost_usd >= 0)",
        name="non_negative",
    ),
)
Index("ix_llm_calls_created_at", llm_calls.c.created_at)
Index("ix_llm_calls_run_id", llm_calls.c.run_id)

# ADR-036: one append-only row per tool call the model made; telemetry, so no foreign keys.
# Arguments are the validated, identity-free tool arguments; a malformed call stores none.
turn_steps = Table(
    "turn_steps",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("conversation_id", UUID(as_uuid=True), nullable=False),
    Column("run_id", UUID(as_uuid=True), nullable=False),
    Column("turn_id", UUID(as_uuid=True), nullable=False),
    Column("step", Integer, nullable=False),
    Column("call_index", Integer, nullable=False),
    Column("tool", Text, nullable=False),
    # none_as_null: a malformed call's None must be SQL NULL, not the JSON value null, or the
    # arguments_iff_valid check rejects the row (and the best-effort write drops it silently).
    Column("arguments", JSONB(none_as_null=True)),
    Column("result_kind", Text, nullable=False),
    Column("result_bytes", Integer),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint(
        "step >= 1 AND call_index >= 0 AND (result_bytes IS NULL OR result_bytes >= 0)",
        name="non_negative",
    ),
    CheckConstraint(
        "(result_kind = 'malformed') = (arguments IS NULL)", name="arguments_iff_valid"
    ),
)
Index("ix_turn_steps_run_id", turn_steps.c.run_id)

policy_controls = Table(
    "policy_controls",
    metadata,
    Column("id", SmallInteger, primary_key=True),
    timestamp("breaker_tripped_at"),
    Column("breaker_reset_by", Text),
    timestamp("breaker_reset_at"),
    Column("sends_enabled", Boolean, nullable=False, server_default=text("true")),
    CheckConstraint("id = 1", name="single_row"),
)

# ADR-035: the help centre ``search_kb`` reads. Written only by the seeds (owner); the runtime
# role may only SELECT. The limits are ``agent.kb``'s, which refuses an article over them.
kb_articles = Table(
    "kb_articles",
    metadata,
    Column("id", Text, primary_key=True),
    Column("title", Text, nullable=False),
    Column("body", Text, nullable=False),
    Column(
        "search",
        TSVECTOR,
        Computed(
            "(setweight(to_tsvector('english'::regconfig, title), 'A'::\"char\") || "
            "setweight(to_tsvector('english'::regconfig, body), 'B'::\"char\"))",
            persisted=True,
        ),
        nullable=False,
    ),
    CheckConstraint("id ~ '^[a-z0-9][a-z0-9-]{0,63}$'", name="id_pattern"),
    CheckConstraint("char_length(title) BETWEEN 1 AND 100", name="title_length"),
    CheckConstraint("char_length(body) BETWEEN 1 AND 1000", name="body_length"),
)
Index("ix_kb_articles_search", kb_articles.c.search, postgresql_using="gin")
