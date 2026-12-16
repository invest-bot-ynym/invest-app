"""financial_facts に scale 列を足す

⚠ **なぜ要るのか**

`val` は BigInteger で、`_to_fact` が整数でない値を捨てていた。
金額と株数は整数で返るのでそれで足りていたが、**EPS のような1株当たりの値は
小数で返る**。2026-08-24 の取り込みで、`EarningsPerShareDiluted` の
**4,782社中 4,446社（93%）が黙って捨てられていた**。
残った336社は「たまたま EPS が整数だった会社」＝偏った標本で、
取り込みは「新規 3,374 件」と表示して成功したように見えていた。

`val` を Numeric へ変えるのではなく、**倍率を掛けた整数**で持つ
（SQLite に float を置かない既存規約。金額をセント整数で持つのと同じ考え方）。
倍率を行ごとに持たせるのは、後から倍率を変えたときに過去の行と混ざらないため。

既存行はすべて金額・株数なので `scale=1` で正しい。

Revision ID: a1c4e7d92b06
Revises: 05f7191083fc
Create Date: 2026-08-24

"""

import sqlalchemy as sa

from alembic import op

revision: str = "a1c4e7d92b06"
down_revision: str | None = "05f7191083fc"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    # 既存行は金額・株数なので 1 で正しい。NOT NULL にするため server_default を置く
    op.add_column(
        "financial_facts",
        sa.Column("scale", sa.Integer(), nullable=False, server_default="1"),
    )


def downgrade() -> None:
    """⚠ **倍率のかかった行が1件でもあれば中止する。**

    列を落とすだけだと、`val=5700, scale=10000`（＝EPS 0.57）が旧コードから
    **「5700」として読まれる**。列が消えるだけでなく、**残った行の意味が
    不可逆に壊れる**。しかも旧コードは何事もなく動くので、誰も気づかない。

    戻したいときは、先に倍率のかかった行を消すか、別の場所へ退避すること。
    「何を失うか」を利用者が決めてから実行する。
    """
    conn = op.get_bind()
    scaled = conn.execute(
        sa.text("SELECT COUNT(*) FROM financial_facts WHERE scale <> 1")
    ).scalar_one()
    if scaled:
        raise RuntimeError(
            f"倍率のかかった行が {scaled} 件あります。"
            "このまま列を落とすと、その値が別の意味の数値として残ります"
            "（例: val=5700 scale=10000 は EPS 0.57 だが、5700 と読まれる）。"
            "先に該当行を削除するか退避してから downgrade してください: "
            "DELETE FROM financial_facts WHERE scale <> 1"
        )
    op.drop_column("financial_facts", "scale")
