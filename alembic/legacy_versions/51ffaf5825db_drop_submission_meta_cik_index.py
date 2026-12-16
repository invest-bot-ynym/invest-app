"""submission_meta の ix_submission_meta_cik を削除 — 一意制約と重複するインデックス。

uq_submission_meta_cik_accn（(cik, accn) の一意制約）が作るインデックスは
先頭列が cik なので、`WHERE cik = ...` の検索はそれだけで賄える。
ix_submission_meta_cik は書き込みコストと管理対象を増やすだけの重複だった。

Revision ID: 51ffaf5825db
Revises: 456e12413c9e
Create Date: 2026-09-07 00:00:00.000000

"""

from collections.abc import Sequence

from alembic import op

revision: str = "51ffaf5825db"
down_revision: str | None = "456e12413c9e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_index("ix_submission_meta_cik", table_name="submission_meta")


def downgrade() -> None:
    op.create_index(
        "ix_submission_meta_cik", "submission_meta", ["cik"], unique=False
    )
