"""rule_changes を追加 — 運用ルールが動いた記録の保存先。

区分・戦略の変更（銘柄あり）と上限額の変更（銘柄なし）を1つの表に混ぜる。
追記専用で、外部キーは張らない（設計書 4-3）。

Revision ID: 05f7191083fc
Revises: 46695a32419a
Create Date: 2026-08-15 13:45:17.494097

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "05f7191083fc"
down_revision: str | None = "46695a32419a"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "rule_changes",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(), nullable=False),
        sa.Column("instrument_id", sa.Integer(), nullable=True),
        sa.Column("symbol", sa.String(), nullable=True),
        sa.Column("field", sa.String(), nullable=False),
        sa.Column("old_value", sa.String(), nullable=True),
        sa.Column("new_value", sa.String(), nullable=True),
        sa.Column("reason", sa.String(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_rule_changes"),
    )
    op.create_index(
        "ix_rule_changes_occurred_at", "rule_changes", ["occurred_at"], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_rule_changes_occurred_at", table_name="rule_changes")
    op.drop_table("rule_changes")
