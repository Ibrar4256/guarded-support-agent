"""turn steps: one append-only row per tool call the model made in a turn (ADR-036)

What the trace view needs and nothing stored before: which tool the model called at each step,
with which (identity-free) arguments, and what kind of result came back. Like `llm_calls`:
telemetry, so no foreign keys (a key check would lock a run row the turn holds), and the runtime
role keeps INSERT and SELECT only. Result bodies are not stored.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "turn_steps",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("conversation_id", sa.UUID(), nullable=False),
        sa.Column("run_id", sa.UUID(), nullable=False),
        sa.Column("turn_id", sa.UUID(), nullable=False),
        sa.Column("step", sa.Integer(), nullable=False),
        sa.Column("call_index", sa.Integer(), nullable=False),
        sa.Column("tool", sa.Text(), nullable=False),
        sa.Column("arguments", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("result_kind", sa.Text(), nullable=False),
        sa.Column("result_bytes", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "step >= 1 AND call_index >= 0 AND (result_bytes IS NULL OR result_bytes >= 0)",
            name=op.f("ck_turn_steps_non_negative"),
        ),
        sa.CheckConstraint(
            "(result_kind = 'malformed') = (arguments IS NULL)",
            name=op.f("ck_turn_steps_arguments_iff_valid"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_turn_steps")),
    )
    op.create_index("ix_turn_steps_run_id", "turn_steps", ["run_id"], unique=False)
    op.execute("REVOKE UPDATE, DELETE, TRUNCATE ON turn_steps FROM agent_app")


def downgrade() -> None:
    op.drop_index("ix_turn_steps_run_id", table_name="turn_steps")
    op.drop_table("turn_steps")
