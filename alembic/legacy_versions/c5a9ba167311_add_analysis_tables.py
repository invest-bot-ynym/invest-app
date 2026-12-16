"""analysis_prompts / analysis_answers / ai_service_links を追加

Phase 4b（設計 docs/specs/2026-09-25-4b-answers-design.md B2）。プロンプトは
画面を開いたとき（GET）に保存し、同じ本文なら1行にまとめる（B1）。回答は
3社ぶんを (prompt_id, ai_service) で1行ずつ持ち、貼り直しは上書きする。
リンクの上書きが無い社は既定の URL（`src/ai/services.py` の `AI_SERVICES`）を使う。

Revision ID: c5a9ba167311
Revises: 9ff25b3d0946
Create Date: 2026-09-25
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c5a9ba167311"
down_revision: str | None = "9ff25b3d0946"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "analysis_prompts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("instrument_id", sa.Integer(), nullable=False),
        sa.Column("symbol", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("basis_date", sa.Date(), nullable=False),
        sa.Column("prompt_text", sa.Text(), nullable=False),
        sa.Column("prompt_sha256", sa.String(), nullable=False),
        sa.Column("facts_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["instrument_id"],
            ["instruments.id"],
            name="fk_analysis_prompts_instruments_instrument_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_analysis_prompts"),
        sa.UniqueConstraint(
            "instrument_id",
            "kind",
            "prompt_sha256",
            name="uq_analysis_prompts_instrument_id_kind_prompt_sha256",
        ),
    )
    op.create_index(
        "ix_analysis_prompts_instrument_id",
        "analysis_prompts",
        ["instrument_id"],
        unique=False,
    )

    op.create_table(
        "analysis_answers",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("prompt_id", sa.Integer(), nullable=False),
        sa.Column("ai_service", sa.String(), nullable=False),
        sa.Column("raw_text", sa.Text(), nullable=False),
        sa.Column("evaluation", sa.String(), nullable=True),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("pros", sa.Text(), nullable=True),
        sa.Column("cons", sa.Text(), nullable=True),
        sa.Column("conditions", sa.Text(), nullable=True),
        sa.Column("pasted_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "ai_service IN ('claude', 'chatgpt', 'gemini')",
            name="ck_analysis_answers_ai_service_is_known",
        ),
        sa.CheckConstraint(
            "evaluation IS NULL OR evaluation IN "
            "('good', 'steady', 'caution', 'worsened', 'unknown')",
            name="ck_analysis_answers_evaluation_is_known",
        ),
        sa.ForeignKeyConstraint(
            ["prompt_id"],
            ["analysis_prompts.id"],
            name="fk_analysis_answers_analysis_prompts_prompt_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_analysis_answers"),
        sa.UniqueConstraint(
            "prompt_id",
            "ai_service",
            name="uq_analysis_answers_prompt_id_ai_service",
        ),
    )
    op.create_index(
        "ix_analysis_answers_prompt_id",
        "analysis_answers",
        ["prompt_id"],
        unique=False,
    )

    op.create_table(
        "ai_service_links",
        sa.Column("service", sa.String(), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "service IN ('claude', 'chatgpt', 'gemini')",
            name="ck_ai_service_links_service_is_known",
        ),
        sa.PrimaryKeyConstraint("service", name="pk_ai_service_links"),
    )


def downgrade() -> None:
    op.drop_table("ai_service_links")

    op.drop_index("ix_analysis_answers_prompt_id", table_name="analysis_answers")
    op.drop_table("analysis_answers")

    op.drop_index("ix_analysis_prompts_instrument_id", table_name="analysis_prompts")
    op.drop_table("analysis_prompts")
