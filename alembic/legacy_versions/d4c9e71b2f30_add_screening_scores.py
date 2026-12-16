"""screening_runs / screening_scores を追加 — スコア計算結果の保存先

画面は外部 API を持たず DB だけを読む（設計
docs/specs/2026-08-14-phase3-market-data-design.md 3章）。バッチが run 単位で
スコアを書き、検証を通った run だけを公開する（同 5-8章）。

公開 run は同時に1つだけ。部分ユニークインデックスで DB に守らせる。

Revision ID: d4c9e71b2f30
Revises: 51ffaf5825db
Create Date: 2026-09-16

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d4c9e71b2f30"
down_revision: str | None = "51ffaf5825db"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "screening_runs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("as_of", sa.DateTime(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("rule_version", sa.String(), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("note", sa.String(), server_default="", nullable=False),
        sa.CheckConstraint(
            "status IN ('running', 'validated', 'published', 'failed')",
            name="ck_screening_runs_status_is_known",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_screening_runs"),
    )
    op.create_index(
        "ix_screening_runs_status", "screening_runs", ["status"], unique=False
    )
    op.create_index(
        "uq_screening_runs_published",
        "screening_runs",
        ["status"],
        unique=True,
        sqlite_where=sa.text("status = 'published'"),
        postgresql_where=sa.text("status = 'published'"),
    )
    op.create_table(
        "screening_scores",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("run_id", sa.Integer(), nullable=False),
        sa.Column("security_id", sa.Integer(), nullable=False),
        sa.Column("cik", sa.Integer(), nullable=True),
        sa.Column("symbol", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("score_kind", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("final", sa.Integer(), nullable=True),
        sa.Column("base_num", sa.BigInteger(), nullable=True),
        sa.Column("base_den", sa.BigInteger(), nullable=True),
        sa.Column("risk_total", sa.Integer(), server_default="0", nullable=False),
        sa.Column("growth_score", sa.Integer(), nullable=True),
        sa.Column("profitability_score", sa.Integer(), nullable=True),
        sa.Column("soundness_score", sa.Integer(), nullable=True),
        sa.Column("valuation_score", sa.Integer(), nullable=True),
        sa.Column("technical_score", sa.Integer(), nullable=True),
        sa.Column(
            "insufficient_axes", sa.String(), server_default="", nullable=False
        ),
        sa.Column(
            "not_acquired_axes", sa.String(), server_default="", nullable=False
        ),
        sa.Column(
            "out_of_scope_axes", sa.String(), server_default="", nullable=False
        ),
        sa.Column("computed_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "base_den IS NULL OR base_den > 0",
            name="ck_screening_scores_den_positive",
        ),
        sa.CheckConstraint(
            "final IS NULL OR (final >= 0 AND final <= 100)",
            name="ck_screening_scores_final_range",
        ),
        sa.CheckConstraint(
            "risk_total <= 0 AND risk_total >= -30",
            name="ck_screening_scores_risk_range",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_screening_scores"),
        sa.UniqueConstraint(
            "run_id", "security_id", "score_kind",
            name="uq_screening_scores_identity",
        ),
    )
    op.create_index(
        "ix_screening_scores_run_id", "screening_scores", ["run_id"], unique=False
    )
    op.create_index(
        "ix_screening_scores_security_id",
        "screening_scores",
        ["security_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_screening_scores_security_id", table_name="screening_scores")
    op.drop_index("ix_screening_scores_run_id", table_name="screening_scores")
    op.drop_table("screening_scores")
    op.drop_index("uq_screening_runs_published", table_name="screening_runs")
    op.drop_index("ix_screening_runs_status", table_name="screening_runs")
    op.drop_table("screening_runs")
