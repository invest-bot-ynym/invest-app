"""instruments を追加 — 登録銘柄（保有・候補）の保存先。

Revision ID: 1abafa104670
Revises: a8992b27f23f
Create Date: 2026-07-31 15:18:19.264887

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "1abafa104670"
down_revision: str | None = "a8992b27f23f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "instruments",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("ticker", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("classification", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("quantity", sa.String(), nullable=True),
        sa.Column("average_cost_cents", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_instruments"),
        sa.UniqueConstraint("ticker", name="uq_instruments_ticker"),
    )


def downgrade() -> None:
    op.drop_table("instruments")
