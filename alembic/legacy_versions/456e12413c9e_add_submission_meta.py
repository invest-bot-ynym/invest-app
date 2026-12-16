"""submission_meta を追加 — SEC submissions API から取得した提出メタデータの保存先。

EDGAR frames の応答には提出日時も書類種別も含まれないため、Point-in-time
判定（設計 4-1-5-1章）の材料をこの表で足す。一意制約は (cik, accn)。

Revision ID: 456e12413c9e
Revises: b7f3a2e5c118
Create Date: 2026-09-01 03:30:43.667247

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "456e12413c9e"
down_revision: str | None = "b7f3a2e5c118"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "submission_meta",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("cik", sa.Integer(), nullable=False),
        sa.Column("accn", sa.String(), nullable=False),
        sa.Column("form", sa.String(), nullable=False),
        sa.Column("filing_date", sa.Date(), nullable=True),
        sa.Column("acceptance_datetime", sa.DateTime(), nullable=False),
        sa.Column("report_date", sa.Date(), nullable=True),
        sa.Column("is_amendment", sa.Boolean(), nullable=False),
        sa.Column("fetched_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_submission_meta"),
        sa.UniqueConstraint("cik", "accn", name="uq_submission_meta_cik_accn"),
    )
    op.create_index(
        "ix_submission_meta_cik", "submission_meta", ["cik"], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_submission_meta_cik", table_name="submission_meta")
    op.drop_table("submission_meta")
