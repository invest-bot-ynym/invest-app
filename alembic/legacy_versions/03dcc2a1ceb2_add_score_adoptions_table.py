"""score_adoptions を追加 — Score run が採用した報告値の由来の保存先

過去 Score run は当時実際に採用した accn をそのまま保持する
（設計 4-1-5-1章 b・計画 docs/plans/2026-09-21-b2-storage-swap.md D6・D10）。

`ScreeningScore` には由来を置けない。一意制約が `(run_id, security_id,
score_kind)` で指標を区別できないうえ、1指標あたりの採用値は1件では
ない（TTM は四半期4本、各四半期が1〜4件の入力を採るため、期間指標1本で
最大32件）。だから別表にする。

⚠ **一意制約は張らない**（D10）。自然な一意キーは `(run_id, security_id,
metric, tag, unit, accn, end, qtrs)` だが、`qtrs` は NULL を取り得て
SQL の UNIQUE は NULL 同士を重複と見なさない。「効いているように見えて
効かない」制約になるので、重複判定は書き込み側（`adopted_facts()` と
run 単位の delete → insert）に任せる。索引は読み出しの形に合わせて
`(run_id, security_id)` の複合索引だけを持つ。

Revision ID: 03dcc2a1ceb2
Revises: 3e6b1c94af27
Create Date: 2026-09-22

"""

import sqlalchemy as sa

from alembic import op

revision: str = "03dcc2a1ceb2"
down_revision: str | None = "3e6b1c94af27"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "score_adoptions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("run_id", sa.Integer(), nullable=False),
        sa.Column("security_id", sa.Integer(), nullable=False),
        sa.Column("metric", sa.String(), nullable=False),
        sa.Column("tag", sa.String(), nullable=False),
        sa.Column("unit", sa.String(), nullable=False),
        sa.Column("accn", sa.String(), nullable=False),
        sa.Column("start", sa.Date(), nullable=True),
        sa.Column("end", sa.Date(), nullable=False),
        sa.Column("qtrs", sa.Integer(), nullable=True),
        sa.Column("acceptance", sa.DateTime(), nullable=False),
        # ⚠ `financial_facts` の qtrs CHECK（NOT NULL 前提）と条件が違う。
        # ここは時点残高の由来で qtrs=NULL を許すので `IS NULL OR` が要る
        # ⚠ **接頭辞を付けずに渡す。** `NAMING_CONVENTION` の
        # `ck_%(table_name)s_%(constraint_name)s` がマイグレーション側にも効くので、
        # 完全形を渡すと `ck_score_adoptions_ck_score_adoptions_qtrs_range` になり、
        # **モデル（`models.py` の `ScoreAdoption`）が作る名前と食い違う**。
        # ⚠ `financial_facts` の2件は「モデルもマイグレーションも二重」で整合して
        # いるので動くが、片方だけ短くすると不整合になる（2026-09-22 に実測）。
        sa.CheckConstraint(
            "qtrs IS NULL OR qtrs BETWEEN 0 AND 4",
            name="qtrs_range",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_score_adoptions"),
    )
    op.create_index(
        "ix_score_adoptions_run_id_security_id",
        "score_adoptions",
        ["run_id", "security_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_score_adoptions_run_id_security_id", table_name="score_adoptions"
    )
    op.drop_table("score_adoptions")
