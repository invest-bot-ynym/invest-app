"""financial_facts を追加 — EDGAR frames から取得した財務の事実の保存先。

採用の判断はここでは行わない（仕様 7-1章）。訂正提出で値が変わっても
上書きせず、accn 違いの別行として積む。一意制約は
(cik, taxonomy, tag, unit, frame, accn) の組で、この組が変わらない
限り訂正提出を弾かない設計になっている。

Revision ID: 46695a32419a
Revises: f8600b80afdc
Create Date: 2026-08-14 10:57:04.308844

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "46695a32419a"
down_revision: str | None = "f8600b80afdc"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "financial_facts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("cik", sa.Integer(), nullable=False),
        sa.Column("taxonomy", sa.String(), nullable=False),
        sa.Column("tag", sa.String(), nullable=False),
        sa.Column("unit", sa.String(), nullable=False),
        sa.Column("frame", sa.String(), nullable=False),
        sa.Column("start", sa.Date(), nullable=True),
        sa.Column("end", sa.Date(), nullable=False),
        sa.Column("val", sa.BigInteger(), nullable=False),
        sa.Column("accn", sa.String(), nullable=False),
        sa.Column("fetched_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_financial_facts"),
        sa.UniqueConstraint(
            "cik",
            "taxonomy",
            "tag",
            "unit",
            "frame",
            "accn",
            name="uq_financial_facts_identity",
        ),
    )
    op.create_index(
        "ix_financial_facts_cik", "financial_facts", ["cik"], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_financial_facts_cik", table_name="financial_facts")
    op.drop_table("financial_facts")
