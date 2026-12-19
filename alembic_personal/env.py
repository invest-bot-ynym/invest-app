"""Alembic の実行環境（personal 系統）。

personal.db の表（schema == "personal"）だけを扱う。版の表は personal.db の中
（alembic_version_personal）に置くので、personal.db を B2 に保存すれば版も一緒に運ばれる。
接続は market の URL から build_engine で作り、personal.db を `personal` として ATTACH する
（personal のパスは `-x personal_path=...`、Config の `personal_path` 属性、
無ければ PERSONAL_DB_PATH の順で決める）。
必ずリポジトリ直下から実行すること（src.storage の import に必要）。
"""

from logging.config import fileConfig
from pathlib import Path
from typing import Any

from sqlalchemy import event

from alembic import context
from src.storage.config import PERSONAL_SCHEMA, database_url, personal_db_path
from src.storage.engine import build_engine
from src.storage.migrate import ALLOW_LEGACY_SIBLING_ATTRIBUTE, raise_if_legacy_layout
from src.storage.models import Base

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata
VERSION_TABLE = "alembic_version_personal"


def _resolved_url() -> str:
    """接続の土台になる market 側の URL（personal は ATTACH で付ける）。"""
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
    """personal の表だけを見る。market の表は別系統の担当。"""
    if type_ == "table":
        return getattr(obj, "schema", None) == PERSONAL_SCHEMA
    return True


def run_migrations_offline() -> None:
    """--sql モード（SQL を出力するだけで DB に触れない）。"""
    context.configure(
        url=_resolved_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=True,
        include_schemas=True,
        include_object=include_object,
        version_table=VERSION_TABLE,
        version_table_schema=PERSONAL_SCHEMA,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    # ⚠ 接続（＝空のファイルができる）より前に、旧 app.db だけがある場所かを見て止める。
    # split_db だけが Config の印で飛ばす
    if not config.attributes.get(ALLOW_LEGACY_SIBLING_ATTRIBUTE):
        raise_if_legacy_layout(_resolved_url())
    # prices は鎖を持たないので、実ファイルには触れず空のメモリ DB を付けるだけにする
    connectable = build_engine(
        _resolved_url(),
        personal_path=_resolved_personal_path(),
        prices_path=Path(":memory:"),
    )
    # ⚠ SQLite の DDL を 1 つのトランザクションに入れる（版の更新も同じ中）。pysqlite は既定では DDL の前に
    # BEGIN を出さず、alembic も SQLite を「DDL は取り消せない」扱いにするので、途中で失敗すると半端に残る。
    # 接続の isolation_level を None にして自分で BEGIN を出し、`transactional_ddl=True` を渡す
    # （SQLAlchemy の公式の組み方）。ATTACH は build_engine の connect の中（BEGIN より前）で済む
    @event.listens_for(connectable, "connect")
    def _manual_transactions(dbapi_connection: Any, _record: Any) -> None:
        dbapi_connection.isolation_level = None

    @event.listens_for(connectable, "begin")
    def _emit_begin(conn: Any) -> None:
        conn.exec_driver_sql("BEGIN")

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            transactional_ddl=True,
            render_as_batch=True,
            include_schemas=True,
            include_object=include_object,
            version_table=VERSION_TABLE,
            version_table_schema=PERSONAL_SCHEMA,
        )
        with context.begin_transaction():
            context.run_migrations()
    connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
