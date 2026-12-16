"""price_fetch_runs / price_selections / price_bars / price_api_calls を追加

Phase 3c-1「株価の取得と保存」の Task 1（設計
docs/plans/2026-09-23-3c1-price-fetch.md）。1 run ごとに選抜・取得結果・
API 呼び出しを記録し、`price_bars` は新しい3 run だけを残して古いものを
刈り取る運用にする（同設計 D7）。

Revision ID: 9f4c2e8a71d3
Revises: c81f4a2d6e09
Create Date: 2026-09-23

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "9f4c2e8a71d3"
down_revision: str | None = "c81f4a2d6e09"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "price_fetch_runs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("as_of_date", sa.Date(), nullable=False),
        sa.Column("screening_run_id", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("note", sa.String(), server_default="", nullable=False),
        sa.CheckConstraint(
            "status IN ('running', 'completed', 'failed')",
            name="ck_price_fetch_runs_status_is_known",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_price_fetch_runs"),
    )
    op.create_index(
        "ix_price_fetch_runs_as_of_date",
        "price_fetch_runs",
        ["as_of_date"],
        unique=False,
    )

    op.create_table(
        "price_selections",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("price_run_id", sa.Integer(), nullable=False),
        sa.Column("security_id", sa.Integer(), nullable=True),
        sa.Column("symbol", sa.String(), nullable=False),
        sa.Column("basis", sa.String(), nullable=False),
        sa.Column("rank", sa.Integer(), nullable=False),
        sa.Column("radar_score", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("reason", sa.String(), server_default="", nullable=False),
        sa.CheckConstraint(
            "basis IN ('holding', 'benchmark', 'candidate')",
            name="ck_price_selections_basis_is_known",
        ),
        sa.CheckConstraint(
            "status IN ('selected', 'excluded_by_cap', 'not_updated', 'fetch_failed')",
            name="ck_price_selections_status_is_known",
        ),
        sa.ForeignKeyConstraint(
            ["price_run_id"],
            ["price_fetch_runs.id"],
            name="fk_price_selections_price_fetch_runs_price_run_id",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_price_selections"),
        sa.UniqueConstraint(
            "price_run_id",
            "symbol",
            name="uq_price_selections_price_run_id_symbol",
        ),
    )
    op.create_index(
        "ix_price_selections_price_run_id",
        "price_selections",
        ["price_run_id"],
        unique=False,
    )

    op.create_table(
        "price_bars",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("price_run_id", sa.Integer(), nullable=False),
        sa.Column("security_id", sa.Integer(), nullable=False),
        sa.Column("adjustment_mode", sa.String(), nullable=False),
        sa.Column("bar_date", sa.Date(), nullable=False),
        sa.Column("open_micros", sa.Integer(), nullable=False),
        sa.Column("high_micros", sa.Integer(), nullable=False),
        sa.Column("low_micros", sa.Integer(), nullable=False),
        sa.Column("close_micros", sa.Integer(), nullable=False),
        sa.Column("volume", sa.Integer(), nullable=True),
        sa.Column(
            "source", sa.String(), server_default="twelve_data", nullable=False
        ),
        sa.CheckConstraint(
            "adjustment_mode IN ('splits', 'all')",
            name="ck_price_bars_adjustment_mode_is_known",
        ),
        sa.ForeignKeyConstraint(
            ["price_run_id"],
            ["price_fetch_runs.id"],
            name="fk_price_bars_price_fetch_runs_price_run_id",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_price_bars"),
        sa.UniqueConstraint(
            "price_run_id",
            "security_id",
            "adjustment_mode",
            "bar_date",
            name="uq_price_bars_price_run_id_security_id_adjustment_mode_bar_date",
        ),
    )
    op.create_index(
        "ix_price_bars_security_id_adjustment_mode_bar_date",
        "price_bars",
        ["security_id", "adjustment_mode", "bar_date"],
        unique=False,
    )

    op.create_table(
        "price_api_calls",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("price_run_id", sa.Integer(), nullable=False),
        sa.Column("called_at", sa.DateTime(), nullable=False),
        sa.Column("symbol", sa.String(), nullable=False),
        sa.Column("adjustment_mode", sa.String(), nullable=False),
        sa.Column("credits", sa.Integer(), nullable=False),
        sa.Column("outcome", sa.String(), nullable=False),
        sa.Column("detail", sa.String(), server_default="", nullable=False),
        sa.CheckConstraint(
            "outcome IN ('ok', 'error')",
            name="ck_price_api_calls_outcome_is_known",
        ),
        sa.ForeignKeyConstraint(
            ["price_run_id"],
            ["price_fetch_runs.id"],
            name="fk_price_api_calls_price_fetch_runs_price_run_id",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_price_api_calls"),
    )
    op.create_index(
        "ix_price_api_calls_price_run_id",
        "price_api_calls",
        ["price_run_id"],
        unique=False,
    )
    op.create_index(
        "ix_price_api_calls_called_at", "price_api_calls", ["called_at"], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_price_api_calls_called_at", table_name="price_api_calls")
    op.drop_index("ix_price_api_calls_price_run_id", table_name="price_api_calls")
    op.drop_table("price_api_calls")

    op.drop_index(
        "ix_price_bars_security_id_adjustment_mode_bar_date", table_name="price_bars"
    )
    op.drop_table("price_bars")

    op.drop_index("ix_price_selections_price_run_id", table_name="price_selections")
    op.drop_table("price_selections")

    op.drop_index("ix_price_fetch_runs_as_of_date", table_name="price_fetch_runs")
    op.drop_table("price_fetch_runs")
