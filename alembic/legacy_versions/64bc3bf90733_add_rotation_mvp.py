"""rotation MVP: 設定4列・earnings_dates・rotation_snapshots を追加

Phase 3c-6「Rotation MVP」の Task 7（設計
docs/specs/2026-09-23-rotation-decision-design.md 9-4・9-6・9-7）。

利益保護の閾値3つ（%）と決算接近の営業日数 N を app_settings に足す
（コードに直接書かない＝CLAUDE.md「運用ルール」）。次回決算日の手入力は
追記専用の earnings_dates、判定履歴は専用の rotation_snapshots に持つ
（change_signals は未設計・未実装のため載せない＝9-7）。

Revision ID: 64bc3bf90733
Revises: d2f6a4c891b3
Create Date: 2026-09-24

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "64bc3bf90733"
down_revision: str | None = "d2f6a4c891b3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. app_settings に4列（既存行があるので server_default 付きで追加）
    with op.batch_alter_table("app_settings") as batch:
        batch.add_column(
            sa.Column(
                "protection_ready_pct",
                sa.Integer(),
                nullable=False,
                server_default="20",
            )
        )
        batch.add_column(
            sa.Column(
                "protection_active_pct",
                sa.Integer(),
                nullable=False,
                server_default="30",
            )
        )
        batch.add_column(
            sa.Column(
                "protection_trailing_pct",
                sa.Integer(),
                nullable=False,
                server_default="40",
            )
        )
        batch.add_column(
            sa.Column(
                "earnings_risk_days",
                sa.Integer(),
                nullable=False,
                server_default="5",
            )
        )
    # server_default は移行のためだけ。以降はアプリが必ず値を入れる
    with op.batch_alter_table("app_settings") as batch:
        batch.alter_column("protection_ready_pct", server_default=None)
        batch.alter_column("protection_active_pct", server_default=None)
        batch.alter_column("protection_trailing_pct", server_default=None)
        batch.alter_column("earnings_risk_days", server_default=None)

    # 2. 次回決算日の手入力（追記専用）
    op.create_table(
        "earnings_dates",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("instrument_id", sa.Integer(), nullable=False),
        sa.Column("earnings_date", sa.Date(), nullable=False),
        sa.Column("entered_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["instrument_id"],
            ["instruments.id"],
            name="fk_earnings_dates_instruments_instrument_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_earnings_dates"),
    )
    op.create_index(
        "ix_earnings_dates_instrument_id",
        "earnings_dates",
        ["instrument_id"],
        unique=False,
    )

    # 3. 判定履歴（1銘柄 × 1価格 run。同じ価格 run はこの表の中で置き換える）
    op.create_table(
        "rotation_snapshots",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("instrument_id", sa.Integer(), nullable=False),
        sa.Column("symbol", sa.String(), nullable=False),
        sa.Column("price_run_id", sa.Integer(), nullable=False),
        sa.Column("evaluation_date", sa.Date(), nullable=False),
        sa.Column("average_cost_cents", sa.Integer(), nullable=True),
        sa.Column("close_micros", sa.Integer(), nullable=False),
        sa.Column("definition_version", sa.String(), nullable=False),
        sa.Column("protection_stage", sa.String(), nullable=True),
        sa.Column("protection_stage_max", sa.String(), nullable=True),
        sa.Column("trend_stage", sa.String(), nullable=True),
        sa.Column("trend_health", sa.String(), nullable=True),
        sa.Column("stop_price_micros", sa.Integer(), nullable=True),
        sa.Column("stop_basis", sa.String(), nullable=True),
        sa.Column("event_risk", sa.String(), nullable=True),
        sa.Column("earnings_date", sa.Date(), nullable=True),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("reasons", sa.Text(), nullable=False),
        sa.Column("unevaluated", sa.Text(), nullable=False),
        sa.Column("evidence", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["instrument_id"],
            ["instruments.id"],
            name="fk_rotation_snapshots_instruments_instrument_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["price_run_id"],
            ["price_fetch_runs.id"],
            name="fk_rotation_snapshots_price_fetch_runs_price_run_id",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_rotation_snapshots"),
        sa.UniqueConstraint(
            "instrument_id",
            "price_run_id",
            name="uq_rotation_snapshots_instrument_id_price_run_id",
        ),
    )
    op.create_index(
        "ix_rotation_snapshots_instrument_id",
        "rotation_snapshots",
        ["instrument_id"],
        unique=False,
    )
    op.create_index(
        "ix_rotation_snapshots_price_run_id",
        "rotation_snapshots",
        ["price_run_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_rotation_snapshots_price_run_id", table_name="rotation_snapshots"
    )
    op.drop_index(
        "ix_rotation_snapshots_instrument_id", table_name="rotation_snapshots"
    )
    op.drop_table("rotation_snapshots")

    op.drop_index("ix_earnings_dates_instrument_id", table_name="earnings_dates")
    op.drop_table("earnings_dates")

    with op.batch_alter_table("app_settings") as batch:
        batch.drop_column("earnings_risk_days")
        batch.drop_column("protection_trailing_pct")
        batch.drop_column("protection_active_pct")
        batch.drop_column("protection_ready_pct")
