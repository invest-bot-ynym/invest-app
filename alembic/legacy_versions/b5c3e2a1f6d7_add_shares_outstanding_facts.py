"""shares_outstanding_facts を追加

Phase 3c-2「発行済株式数」の Task 2（表とマイグレーション）。
EDGAR から取得した発行済株式数を、事実そのままで保存する。

Revision ID: b5c3e2a1f6d7
Revises: 9f4c2e8a71d3
Create Date: 2026-09-24

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "b5c3e2a1f6d7"
down_revision: str | None = "9f4c2e8a71d3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "shares_outstanding_facts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("cik", sa.Integer(), nullable=False),
        sa.Column("accn", sa.String(), nullable=False),
        sa.Column("end", sa.Date(), nullable=False),
        sa.Column("filed", sa.Date(), nullable=False),
        sa.Column("form", sa.String(), nullable=False),
        sa.Column("val", sa.Integer(), nullable=False),
        sa.Column("fetched_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_shares_outstanding_facts"),
        sa.UniqueConstraint(
            "cik",
            "accn",
            "end",
            "val",
            name="uq_shares_outstanding_facts_identity",
        ),
    )
    op.create_index(
        "ix_cik",
        "shares_outstanding_facts",
        ["cik"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_cik", table_name="shares_outstanding_facts")
    op.drop_table("shares_outstanding_facts")
