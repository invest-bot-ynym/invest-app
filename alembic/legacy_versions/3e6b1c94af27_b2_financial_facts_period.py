"""financial_facts へ qtrs を足し、frame を消し、一意制約を実期間で張り替える

⚠ **なぜ要るのか**

方式B（SEC の一括配布データ FSDS）に `frame`（CY2025Q1 のような要求側の
暦年期間ラベル）は存在しない。行が持つのは実期間（`ddate` = 期末日と
`qtrs` = 四半期数）だけ。

- **`qtrs`**: 設計 6-2節。0=時点値 / 1=3か月 / 2〜4=累計。
  ⚠ **SEC が明示した値で、`start`/`end` からの推定より強い情報**（設計 7-2節）。
- **一意制約**: `frame` を抜いて `(cik, taxonomy, tag, unit, end, qtrs, accn)` へ。
  ⚠ **`frame` を nullable にして残す案は採れない**（設計 7-1節）。
  SQLite の UNIQUE では NULL 同士が「異なる値」になり、取り込みを再実行する
  たびに重複行が積まれて冪等性が壊れる。だから列ごと消す。
- **CHECK**: `qtrs BETWEEN 0 AND 4`。⚠ **DB 側でも守る**
  （取り込み側の検査だけに頼ると、ORM 直書きや生 SQL が通ってしまう）。

⚠ **既存行は保てない**（設計 7-2節）。方式A で取り込んだ行は `qtrs` を持たず、
`frame` からも復元できない（`CY2025Q1` は要求した暦年期間であって、
その行の実際の四半期数ではない）。

Revision ID: 3e6b1c94af27
Revises: a9ff63d88f18
Create Date: 2026-09-21

"""

import sqlalchemy as sa

from alembic import op

revision: str = "3e6b1c94af27"
down_revision: str | None = "a9ff63d88f18"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    # ⚠ **既存行を消す。**`qtrs` は NOT NULL だが、方式A で入った行の
    # 四半期数は復元できない（設計 7-2節）。既定値で埋めると「実期間として
    # 正しい値」が入っていないのに正しく見えてしまうので、行ごと捨てる。
    # ⚠ **空のテーブルへ当てる前提のマイグレーション。**
    #   本番への反映は B-4 が作業用コピーの上で行う
    #   （docs/specs/2026-09-19-db-swap-design.md 2-1節）
    op.execute("DELETE FROM financial_facts")
    # ⚠ batch_alter_table を使う（SQLite は ALTER TABLE ... DROP COLUMN や
    # 制約の張り替えを直接は扱えない）
    with op.batch_alter_table("financial_facts") as batch:
        batch.add_column(sa.Column("qtrs", sa.Integer(), nullable=False))
        batch.drop_column("frame")
        batch.drop_constraint("uq_financial_facts_identity", type_="unique")
        batch.create_unique_constraint(
            "uq_financial_facts_identity",
            ["cik", "taxonomy", "tag", "unit", "end", "qtrs", "accn"],
        )
        batch.create_check_constraint(
            "ck_financial_facts_qtrs_range", "qtrs BETWEEN 0 AND 4"
        )


def downgrade() -> None:
    # ⚠ **戻せない。**`frame`（要求した暦年期間ラベル）は `end` / `qtrs` からは
    # 作れないので、列を戻しても空文字で埋めるしかない。既存行があれば
    # `frame` が空の行として残り、方式A の一意制約
    # `(cik, taxonomy, tag, unit, frame, accn)` の下では別の同一性になる。
    # ⚠ **この downgrade は「スキーマの形を戻すだけ」で、データは戻らない。**
    with op.batch_alter_table("financial_facts") as batch:
        batch.drop_constraint("ck_financial_facts_qtrs_range", type_="check")
        batch.drop_constraint("uq_financial_facts_identity", type_="unique")
        batch.add_column(
            sa.Column("frame", sa.String(), nullable=False, server_default="")
        )
        batch.create_unique_constraint(
            "uq_financial_facts_identity",
            ["cik", "taxonomy", "tag", "unit", "frame", "accn"],
        )
        batch.drop_column("qtrs")
