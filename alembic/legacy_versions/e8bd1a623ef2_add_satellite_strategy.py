"""戦略列と戦略別上限を追加する。

instruments.strategy（サテライトの乗換／育成）を追加し、既存のサテライト
銘柄は乗換戦略（rotation）へ移行する。乗換戦略の上限は現行の
satellite_limit_cents と同値なので、移行によって上限が緩まない
（設計書 docs/specs/2026-08-12-satellite-strategy-design.md 5-3）。

app_settings.satellite_limit_cents は rotation_limit_cents へ改名し、
育成戦略の上限 multibagger_limit_cents（既定 $50,000 = 5,000,000セント）を
新設する。

⚠ downgrade は戦略を失う。育成戦略の銘柄がある状態で戻すと、
どれが育成戦略だったかは復元できない。

Revision ID: e8bd1a623ef2
Revises: fc72f942dda2
Create Date: 2026-08-12 13:44:49.897094

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e8bd1a623ef2"
down_revision: str | None = "fc72f942dda2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. NULL 許容で追加する（既存行があるので NOT NULL では入らない）
    with op.batch_alter_table("instruments") as batch:
        batch.add_column(sa.Column("strategy", sa.String(), nullable=True))

    # 2. 既存のサテライトを乗換にする。乗換の上限は現行と同値なので上限が緩まない
    op.execute(
        "UPDATE instruments SET strategy = 'rotation' "
        "WHERE classification = 'satellite'"
    )

    # 3. 中身を埋めてから制約を付ける（先に付けると既存行が違反して失敗する）
    with op.batch_alter_table("instruments") as batch:
        batch.create_check_constraint(
            "strategy_matches_classification",
            "(classification = 'core' AND strategy IS NULL)"
            " OR (classification = 'satellite' AND strategy IS NOT NULL)",
        )

    # 4. 上限を改名する
    with op.batch_alter_table("app_settings") as batch:
        batch.alter_column("satellite_limit_cents", new_column_name="rotation_limit_cents")

    # 5. 育成の上限を足す。既定 $50,000（= 5,000,000 セント）
    with op.batch_alter_table("app_settings") as batch:
        batch.add_column(
            sa.Column(
                "multibagger_limit_cents",
                sa.Integer(),
                nullable=False,
                server_default="5000000",
            )
        )
    # server_default は移行のためだけ。以降はアプリが必ず値を入れる
    with op.batch_alter_table("app_settings") as batch:
        batch.alter_column("multibagger_limit_cents", server_default=None)


def downgrade() -> None:
    with op.batch_alter_table("app_settings") as batch:
        batch.drop_column("multibagger_limit_cents")
        batch.alter_column("rotation_limit_cents", new_column_name="satellite_limit_cents")
    with op.batch_alter_table("instruments") as batch:
        # 命名規約（ck_%(table_name)s_%(constraint_name)s）が二重適用されるため、
        # create 側と同じ短い名前を渡す（フル名を渡すと接頭辞が2重に付く）
        batch.drop_constraint("strategy_matches_classification", type_="check")
        batch.drop_column("strategy")
