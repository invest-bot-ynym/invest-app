"""financial_facts.scale に CHECK (scale >= 1) を足す

⚠ **なぜ別のマイグレーションなのか**

`scale` 列を足した `a1c4e7d92b06` は既に実DBへ適用済みで、
倍率のかかった行があるため downgrade もできない（あちらの docstring 参照）。
だから制約は後追いで足す。

⚠ **なぜ要るのか**

倍率が 0 だと全部の値が 0 になり、読み出し時（`val / scale`）でゼロ除算する。
負数も意味を持たない。`parse_frame` の入口では弾いているが、
**ORM 直書きや生 SQL からは素通り**するので、DB 側でも塞ぐ。

SQLite は ALTER TABLE で制約を足せないため、`batch_alter_table` が
テーブルを作り直して移し替える。

Revision ID: b7f3a2e5c118
Revises: a1c4e7d92b06
Create Date: 2026-08-25

"""

import sqlalchemy as sa

from alembic import op

revision: str = "b7f3a2e5c118"
down_revision: str | None = "a1c4e7d92b06"
branch_labels: str | None = None
depends_on: str | None = None

# ⚠ 実際に付く名前は `ck_financial_facts_ck_financial_facts_scale_positive` になる。
# `MetaData` の命名規約が `ck_%(table_name)s_` を前置するため、ここで渡した名前に
# もう一度テーブル名が付く。**動作には影響しない**（drop 側も同じ規約を通るので対称）。
# 名前を短くするには規約に合わせて "scale_positive" だけを渡せばよいが、
# 実DB へ適用済みなので、直すならテーブルの作り直しが2回要る。今は名前だけの問題として残す。
_CHECK_NAME = "ck_financial_facts_scale_positive"


def upgrade() -> None:
    # 制約を足す前に、既に違反している行が無いことを確かめる。
    # 残っていると作り直しの途中で落ち、原因が読みにくい
    conn = op.get_bind()
    bad = conn.execute(
        sa.text("SELECT COUNT(*) FROM financial_facts WHERE scale < 1")
    ).scalar_one()
    if bad:
        raise RuntimeError(
            f"scale が 1 未満の行が {bad} 件あります。"
            "先に修正するか削除してから実行してください: "
            "SELECT * FROM financial_facts WHERE scale < 1"
        )
    with op.batch_alter_table("financial_facts") as batch:
        batch.create_check_constraint(_CHECK_NAME, "scale >= 1")


def downgrade() -> None:
    with op.batch_alter_table("financial_facts") as batch:
        batch.drop_constraint(_CHECK_NAME, type_="check")
