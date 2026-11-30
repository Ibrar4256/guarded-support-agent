"""An index on conversations.user_id, for the chat API's per-user limits (ADR-031 Part 4) and
the existing GET /conversations listing, which filtered on it with no index until now.

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-30
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NAME = "ix_conversations_user_id"


def upgrade() -> None:
    op.create_index(NAME, "conversations", ["user_id"])


def downgrade() -> None:
    op.drop_index(NAME, table_name="conversations")
