"""baseline — テーブルはまだ作らない。履歴の起点。

テーブルは Phase 2 の各機能の設計が決まるたびに、新しいリビジョンで追加する。

Revision ID: c72fc8b954bc
Revises:
Create Date: 2026-07-31 12:01:13.130859

"""

from collections.abc import Sequence

revision: str = "c72fc8b954bc"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
