"""instruments に投資理由・継続条件・見直し条件・売却理由の4列を足す（4a Task 1）。

すべて NULL 許容の Text。既存行は NULL のまま（「未記入」）。空文字はアプリ側で
NULL に正規化して保存する（設計 2026-09-25 3-2）。downgrade は4列を落とす
（記入した内容は失われる）。

Revision ID: 9ff25b3d0946
Revises: 64bc3bf90733
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "9ff25b3d0946"
down_revision: str | None = "64bc3bf90733"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMNS = ("thesis", "hold_conditions", "review_conditions", "exit_reasons")


def upgrade() -> None:
    with op.batch_alter_table("instruments") as batch:
        for name in _COLUMNS:
            batch.add_column(sa.Column(name, sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("instruments") as batch:
        for name in reversed(_COLUMNS):
            batch.drop_column(name)
