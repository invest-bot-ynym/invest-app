"""submission_meta へ提出由来の3列（fye / filing_fy / filing_fp）を足す

⚠ **なぜ要るのか**

方式B（SEC の一括配布データ FSDS）の `sub.txt` は、提出ごとに
`fye`（決算期末 MMDD）/ `fy`（会計年度）/ `fp`（会計期）を持つ。

- **`filing_fy` / `filing_fp`**: 設計書 3-4節の保存契約。
  ⚠ **`CandidateFact` の行自身の `fy` / `fp` へ流さない。**
  名前が「会計年度・会計期」だと実装者が行の年度判定や結合キーに使い、
  **それがまさに比較期間の混入を起こす**（同 6-1節）。だから別名で持つ。
  ⚠ **提出1件に1つの値なので、fact の表には持たせない**
  （持たせると行ごとに同じ値が重複し、行の属性だと誤読される）。
- **`fye`**: `fye_month`（決算期末グリッドの月）の供給に要る。
  ⚠ **設計書 3-4節の保存契約はこの列を挙げていなかった**が、
  `src/scoring/periods.py` の `FyeSource` は `fye` / `period` / `accepted` の
  3つを取り、この表が持っていたのは後ろ2つ（`report_date` /
  `acceptance_datetime`）だけだった。
  実装計画 `docs/plans/2026-09-21-b2-storage-swap.md` の D2 で裁定した。
  ⚠ **月だけへ落とさず `MMDD` のまま持つ。**`DD` を捨てる判断は
  `grid_month()` が持つ（`fye=0229` の企業は非閏年に `ddate` が `0228` に
  なるため、「その月の末日」で作る）。保存側で先に落とすと判断が2箇所に散る。

⚠ **3列とも nullable。** 現行の submissions API 経路（方式A）では埋まらないので、
NOT NULL にすると既存の提出メタを保存できなくなる。

⚠ **既存行は失われない。**この移行は列を足すだけで、値の移送を要求しない。

Revision ID: a9ff63d88f18
Revises: d4c9e71b2f30
Create Date: 2026-09-21

"""

import sqlalchemy as sa

from alembic import op

revision: str = "a9ff63d88f18"
down_revision: str | None = "d4c9e71b2f30"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    # ⚠ batch_alter_table を使う（SQLite は ALTER TABLE ... DROP COLUMN を
    # 直接は扱えない。downgrade を対称に書けるよう upgrade も同じ形にする）
    with op.batch_alter_table("submission_meta") as batch:
        batch.add_column(sa.Column("filing_fy", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("filing_fp", sa.String(), nullable=True))
        batch.add_column(sa.Column("fye", sa.String(), nullable=True))


def downgrade() -> None:
    # ⚠ 3列を落とすだけ。方式A の経路はこれらを書かないので、
    # 戻しても失われる情報は無い（方式B で取り込んだ分は落ちる）
    with op.batch_alter_table("submission_meta") as batch:
        batch.drop_column("fye")
        batch.drop_column("filing_fp")
        batch.drop_column("filing_fy")
