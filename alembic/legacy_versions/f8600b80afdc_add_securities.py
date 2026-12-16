"""securities を追加 — EDGAR ティッカー辞書の取り込み先。

Revision ID: f8600b80afdc
Revises: e8bd1a623ef2
Create Date: 2026-08-14 09:23:33.112533

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "f8600b80afdc"
down_revision: str | None = "e8bd1a623ef2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "securities",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("symbol", sa.String(), nullable=False),
        sa.Column("cik", sa.Integer(), nullable=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("exchange", sa.String(), nullable=True),
        sa.Column("is_etf", sa.Boolean(), nullable=False),
        sa.Column("is_test_issue", sa.Boolean(), nullable=False),
        sa.Column("financial_status", sa.String(), nullable=True),
        sa.Column("eligibility", sa.String(), nullable=False),
        sa.Column("reason", sa.String(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "(eligibility = 'eligible' AND reason IS NULL)"
            " OR (eligibility <> 'eligible' AND reason IS NOT NULL)",
            name="reason_matches_eligibility",
        ),
        sa.CheckConstraint(
            "eligibility IN ('eligible', 'excluded', 'pending')",
            name="eligibility_is_known",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_securities"),
        sa.UniqueConstraint("symbol", name="uq_securities_symbol"),
    )


def downgrade() -> None:
    op.drop_table("securities")
