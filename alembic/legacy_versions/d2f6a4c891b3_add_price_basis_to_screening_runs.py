"""screening_runs に価格 run の基準を追加

Phase 3c-5「戦略スコア」の Task 5（F8）。バリュエーション軸がどの価格 run・
評価日を基準にしたかをスコア run に残す（4-1-1章「price_as_of を保存する」）。
外部キーは張らない方針（models.py）に合わせ、id と評価日をそのまま持つだけ。

Revision ID: d2f6a4c891b3
Revises: b5c3e2a1f6d7
Create Date: 2026-09-24

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d2f6a4c891b3"
down_revision: str | None = "b5c3e2a1f6d7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("screening_runs") as batch:
        batch.add_column(sa.Column("price_run_id", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("price_as_of", sa.Date(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("screening_runs") as batch:
        batch.drop_column("price_as_of")
        batch.drop_column("price_run_id")
