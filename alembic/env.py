"""Alembic の実行環境（market 系統）。接続先とモデル metadata をアプリ側の定義へ寄せる。

必ずリポジトリ直下から実行すること（src.storage の import に必要）。
personal の表（schema == "personal"）は別系統（alembic_personal/）が扱うので、ここでは見ない。
接続は build_engine で作るので、personal.db が `personal` として ATTACH される
（personal のパスは `-x personal_path=...`、Config の `personal_path` 属性、
無ければ PERSONAL_DB_PATH の順で決める）。
"""

from logging.config import fileConfig
from pathlib import Path
from typing import Any

from alembic import context
from src.storage.config import (
    PERSONAL_SCHEMA,
    PRICES_SCHEMA,
    database_url,
    personal_db_path,
)
from src.storage.engine import build_engine
from src.storage.migrate import ALLOW_LEGACY_SIBLING_ATTRIBUTE, raise_if_legacy_layout
from src.storage.models import Base

config = context.config

if config.config_file_name is not None:
    # 既定の disable_existing_loggers=True だと、import 済みのアプリ側ロガー
    # （src.* など）が無効化されてログが消えるため、明示的に無効化を止める
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def _resolved_url() -> str:
    """テストが差し込んだ sqlalchemy.url を優先し、無ければアプリの設定に従う。"""
    return config.get_main_option("sqlalchemy.url") or database_url()


def _resolved_personal_path() -> Path:
    """`-x personal_path=` → Config の属性 → PERSONAL_DB_PATH の順。"""
    from_x = context.get_x_argument(as_dictionary=True).get("personal_path")
    if from_x:
        return Path(from_x)
    from_attr = config.attributes.get("personal_path")
    if from_attr:
        return Path(from_attr)
    return personal_db_path()


def include_object(
    obj: Any, name: str | None, type_: str, reflected: bool, compare_to: Any
) -> bool:
    """personal の表は別系統の担当、prices の表は鎖を持たない（`ensure_prices_schema` が作る）。
    market の autogenerate・比較から外す。"""
    # Column・Index・制約は schema を持たないので、親の表の schema で判定する
    schema = obj.schema if type_ == "table" else getattr(obj.table, "schema", None)
    return schema not in (PERSONAL_SCHEMA, PRICES_SCHEMA)


def run_migrations_offline() -> None:
    """--sql モード（SQL を出力するだけで DB に触れない）。"""
    context.configure(
        url=_resolved_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=True,
        include_object=include_object,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """通常モード。render_as_batch は SQLite の ALTER 制限への対策。

    ⚠ 接続（＝空のファイルができる）より前に、旧 app.db だけがある場所かを見て止める。
    split_db だけが Config の印で飛ばす。
    """
    if not config.attributes.get(ALLOW_LEGACY_SIBLING_ATTRIBUTE):
        raise_if_legacy_layout(_resolved_url())
    # prices は鎖を持たないので、実ファイルには触れず空のメモリ DB を付けるだけにする
    connectable = build_engine(
        _resolved_url(),
        personal_path=_resolved_personal_path(),
        prices_path=Path(":memory:"),
    )
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=True,
            include_object=include_object,
        )
        with context.begin_transaction():
            context.run_migrations()
    connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
