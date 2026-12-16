"""app_settings を追加 — 運用ルールの保存先（単一行 id=1）。

Revision ID: a8992b27f23f
Revises: c72fc8b954bc
Create Date: 2026-07-31 13:21:54.662598

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a8992b27f23f"
down_revision: str | None = "c72fc8b954bc"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "app_settings",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("satellite_limit_cents", sa.Integer(), nullable=False),
        sa.Column("max_holdings", sa.Integer(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_app_settings"),
    )


def downgrade() -> None:
    op.drop_table("app_settings")
