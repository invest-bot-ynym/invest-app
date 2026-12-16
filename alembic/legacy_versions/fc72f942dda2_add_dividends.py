"""dividends を追加 — 配当CSV取り込みの保存先。

Revision ID: fc72f942dda2
Revises: 1abafa104670
Create Date: 2026-08-02 03:22:37.413346

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "fc72f942dda2"
down_revision: str | None = "1abafa104670"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "dividends",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("received_on", sa.Date(), nullable=False),
        sa.Column("account", sa.String(), nullable=False),
        sa.Column("product", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("ticker", sa.String(), nullable=True),
        sa.Column("quantity", sa.String(), nullable=False),
        sa.Column("amount_jpy", sa.String(), nullable=False),
        sa.Column("dedup_key", sa.String(), nullable=False),
        sa.Column("source_file", sa.String(), nullable=False),
        sa.Column("imported_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_dividends"),
        sa.UniqueConstraint("dedup_key", name="uq_dividends_dedup_key"),
    )


def downgrade() -> None:
    op.drop_table("dividends")
