"""screening_scores の Base Score 丸め前の値を分子・分母の2列から文字列1列へ移す

⚠ **なぜ要るのか**（2026-09-23）

Base Score の丸め前の値（`fractions.Fraction`）を `base_num` / `base_den`
（BigInteger＝SQLite では 64bit 整数）へそのまま入れていた。3軸の重み付き和で
分母が 64〜171 ビットに膨らむため、実データで初めて `scores` を通したところ
`OverflowError: Python int too large to convert to SQLite INTEGER` で落ちた。
既約化済みの値なので、既約化では直らない。

**近似・途中丸めはしない**（設計 scoring 7-5章「丸め前の値も保存する」）。
だから TEXT 列 `base_exact` に `"分子/分母"`（分母は正・既約）を入れ、
読み出しは `Fraction(str)` で戻す。桁数の上限が無くなる。

- **CHECK**: `base_exact IS NULL OR base_exact LIKE '%/%'`。
  ⚠ 分母が正・既約であることまでは SQL で検査しない（多倍長の gcd を SQL で
  書けない）。**書き込み側（`screening_scores_repo`）が Python で検査する。**
- ⚠ 制約名は**接頭辞を付けずに**渡す。`NAMING_CONVENTION` の
  `ck_%(table_name)s_` がマイグレーション側にも効くので、完全形を渡すと
  テーブル名が二重に付き、モデルの名前と食い違う（`03dcc2a1ceb2` の docstring）。

⚠ **消す側の `den_positive` は、DB 上の実名が
`ck_screening_scores_ck_screening_scores_den_positive`（二重）になっている**
（`d4c9e71b2f30` が完全形を渡したため）。drop にも同じ完全形を渡すと
規約を通って同じ二重の名前へ展開されるので、対称に消せる。

Revision ID: 7b3e5d91c2a4
Revises: 03dcc2a1ceb2
Create Date: 2026-09-23

"""

import sqlalchemy as sa

from alembic import op

revision: str = "7b3e5d91c2a4"
down_revision: str | None = "03dcc2a1ceb2"
branch_labels: str | None = None
depends_on: str | None = None

# `d4c9e71b2f30` が付けた名前（実名は二重になっている。docstring 参照）
_OLD_CHECK_NAME = "ck_screening_scores_den_positive"
# 規約で `ck_screening_scores_base_exact_format` に展開される（モデルと一致）
_NEW_CHECK_NAME = "base_exact_format"

# SQLite の INTEGER（64bit 符号付き）に入る範囲
_INT64_MIN = -(2**63)
_INT64_MAX = 2**63 - 1


def upgrade() -> None:
    with op.batch_alter_table("screening_scores") as batch:
        batch.add_column(sa.Column("base_exact", sa.String(), nullable=True))
    # 既存行は分子・分母がどちらも入っているものだけ移す（片方だけの行は
    # 丸め前の値として読めないので、読み出し側でも従来から None 扱いだった）
    op.execute(
        "UPDATE screening_scores "
        "SET base_exact = CAST(base_num AS TEXT) || '/' || CAST(base_den AS TEXT) "
        "WHERE base_num IS NOT NULL AND base_den IS NOT NULL"
    )
    with op.batch_alter_table("screening_scores") as batch:
        batch.drop_constraint(_OLD_CHECK_NAME, type_="check")
        batch.drop_column("base_num")
        batch.drop_column("base_den")
        batch.create_check_constraint(
            _NEW_CHECK_NAME, "base_exact IS NULL OR base_exact LIKE '%/%'"
        )


def _split_exact(value: str) -> tuple[int, int]:
    """`"分子/分母"` を整数2つへ分ける。形が崩れていれば例外。"""
    num_text, sep, den_text = value.partition("/")
    if not sep:
        raise RuntimeError(f"base_exact の形が不正: {value!r}")
    return int(num_text), int(den_text)


def downgrade() -> None:
    # ⚠ **64bit に収まらない値が1件でもあれば拒む。** 旧形式では保存できず、
    # 黙って丸めると「丸め前の値」が失われる
    conn = op.get_bind()
    rows = conn.execute(
        sa.text(
            "SELECT id, base_exact FROM screening_scores "
            "WHERE base_exact IS NOT NULL"
        )
    ).all()
    converted: list[dict[str, int]] = []
    too_large: list[int] = []
    for row_id, exact in rows:
        num, den = _split_exact(exact)
        if not (
            _INT64_MIN <= num <= _INT64_MAX and _INT64_MIN <= den <= _INT64_MAX
        ):
            too_large.append(row_id)
            continue
        converted.append({"id": row_id, "num": num, "den": den})
    if too_large:
        raise RuntimeError(
            f"分子か分母が 64bit 整数に収まらない行が {len(too_large)} 件あり、"
            "旧形式（base_num / base_den）へ戻せません: "
            "SELECT id, base_exact FROM screening_scores WHERE id IN "
            f"({', '.join(str(i) for i in too_large[:20])}"
            f"{', ...' if len(too_large) > 20 else ''})"
        )
    with op.batch_alter_table("screening_scores") as batch:
        batch.add_column(sa.Column("base_num", sa.BigInteger(), nullable=True))
        batch.add_column(sa.Column("base_den", sa.BigInteger(), nullable=True))
    if converted:
        conn.execute(
            sa.text(
                "UPDATE screening_scores SET base_num = :num, base_den = :den "
                "WHERE id = :id"
            ),
            converted,
        )
    with op.batch_alter_table("screening_scores") as batch:
        batch.drop_constraint(_NEW_CHECK_NAME, type_="check")
        batch.drop_column("base_exact")
        batch.create_check_constraint(
            _OLD_CHECK_NAME, "base_den IS NULL OR base_den > 0"
        )
