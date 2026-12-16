"""submission_meta に出所の列と items を足す（B-5。analysis-framework-review 8章 裁定#2 ③）

⚠ **なぜ要るのか**

裁定#2 は `submission_meta` の所有・更新契約を決めた: FSDS が正で、submissions API は
FSDS 由来の共通列を上書きしない。そのためには**行ごとに「誰が書いた値か」**を持つ必要がある。
出所は行全体ではなく2列で持つ（裁定#2 ③。計画 `docs/plans/2026-09-23-b5-legacy-removal.md` G2）。

- **`metadata_source`**: 共通列（`form` / `filing_date` / `acceptance_datetime` /
  `report_date` / `is_amendment`）と `fye` / `filing_fy` / `filing_fp` の出所。
  `'fsds'` か `'submissions_api'`。NOT NULL。
- **`items`**: submissions API の `filings.recent.items`（例 `"2.02,9.01"`）。
  ⚠ **`""` は「API が見て、項目が無かった」、NULL は「API で見ていない」。**
- **`items_source`**: `items` の出所。今は `'submissions_api'` だけ。
  ⚠ `items` と NULL の有無をそろえる CHECK を張る（片方だけ埋まった行を作らせない）。

**既存行の `metadata_source` は `filing_date` の有無で埋める**（計画 G3）:
FSDS 経路は `filing_date` を常に None で保存し（`src/market/fsds/convert.py`）、
submissions API 経路は `filingDate` を持つ。
⚠ API の応答で `filingDate` が欠けた行は `'fsds'` に分類されうる（本番は B-4a の差し替えで
`submission_meta` を空にしてから FSDS だけを入れたので、全行が `'fsds'` になるはず）。

⚠ 制約名は**接頭辞を付けずに**渡す。`NAMING_CONVENTION` の `ck_%(table_name)s_` が
マイグレーション側にも効くので、完全形を渡すとテーブル名が二重に付く
（`7b3e5d91c2a4` の docstring）。実名は `ck_submission_meta_<名前>` になる。

Revision ID: c81f4a2d6e09
Revises: 7b3e5d91c2a4
Create Date: 2026-09-23

"""

import sqlalchemy as sa

from alembic import op

revision: str = "c81f4a2d6e09"
down_revision: str | None = "7b3e5d91c2a4"
branch_labels: str | None = None
depends_on: str | None = None

# 規約で `ck_submission_meta_<名前>` に展開される（モデルと一致）
_CHECK_METADATA_SOURCE = "metadata_source"
_CHECK_ITEMS_SOURCE = "items_source"
_CHECK_ITEMS_PAIR = "items_pair"


def upgrade() -> None:
    with op.batch_alter_table("submission_meta") as batch:
        batch.add_column(sa.Column("metadata_source", sa.String(), nullable=True))
        batch.add_column(sa.Column("items", sa.String(), nullable=True))
        batch.add_column(sa.Column("items_source", sa.String(), nullable=True))
    op.execute(
        "UPDATE submission_meta SET metadata_source = "
        "CASE WHEN filing_date IS NULL THEN 'fsds' ELSE 'submissions_api' END"
    )
    with op.batch_alter_table("submission_meta") as batch:
        batch.alter_column(
            "metadata_source", existing_type=sa.String(), nullable=False
        )
        batch.create_check_constraint(
            _CHECK_METADATA_SOURCE,
            "metadata_source IN ('fsds', 'submissions_api')",
        )
        batch.create_check_constraint(
            _CHECK_ITEMS_SOURCE,
            "items_source IS NULL OR items_source = 'submissions_api'",
        )
        batch.create_check_constraint(
            _CHECK_ITEMS_PAIR,
            "(items IS NULL) = (items_source IS NULL)",
        )


def downgrade() -> None:
    with op.batch_alter_table("submission_meta") as batch:
        batch.drop_constraint(_CHECK_ITEMS_PAIR, type_="check")
        batch.drop_constraint(_CHECK_ITEMS_SOURCE, type_="check")
        batch.drop_constraint(_CHECK_METADATA_SOURCE, type_="check")
        batch.drop_column("items_source")
        batch.drop_column("items")
        batch.drop_column("metadata_source")
