"""kb articles: the help centre search_kb reads (ADR-035)

Written only by the seeds, as the owner; the runtime role reads it and nothing else, so a
compromised service can't plant an article. A generated ``tsvector`` (title weighted above the
body) with a GIN index serves ``websearch_to_tsquery``. No foreign keys: nothing references an
article, which is what lets the seed delete one the repo no longer has.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-03
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "kb_articles",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column(
            "search",
            postgresql.TSVECTOR(),
            sa.Computed(
                "(setweight(to_tsvector('english'::regconfig, title), 'A'::\"char\") || "
                "setweight(to_tsvector('english'::regconfig, body), 'B'::\"char\"))",
                persisted=True,
            ),
            nullable=False,
        ),
        sa.CheckConstraint(
            "id ~ '^[a-z0-9][a-z0-9-]{0,63}$'", name=op.f("ck_kb_articles_id_pattern")
        ),
        sa.CheckConstraint(
            "char_length(title) BETWEEN 1 AND 100", name=op.f("ck_kb_articles_title_length")
        ),
        sa.CheckConstraint(
            "char_length(body) BETWEEN 1 AND 1000", name=op.f("ck_kb_articles_body_length")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_kb_articles")),
    )
    op.create_index(
        "ix_kb_articles_search", "kb_articles", ["search"], unique=False, postgresql_using="gin"
    )
    op.execute("REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON kb_articles FROM agent_app")


def downgrade() -> None:
    op.drop_index("ix_kb_articles_search", table_name="kb_articles", postgresql_using="gin")
    op.drop_table("kb_articles")
