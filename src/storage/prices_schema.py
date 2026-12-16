"""株価の 4 表（prices.db）の作成と版の確認。

日足は Twelve Data から取り直せるキャッシュなので、Alembic の鎖は持たない。
表を作り、版（`PRICES_SCHEMA_VERSION`）が違えば全部を消して作り直す（P3 判断 1）。
PC・Actions・ブラウザが同じ表と同じ計算の関数を使う。

⚠ alembic を読まない（ブラウザの中＝Pyodide でも動かすため）。
"""

from sqlalchemy import Connection, Engine, Table, text

from src.storage.config import PRICES_SCHEMA
from src.storage.models import Base

# 表の形（models.py の 4 表・prices_meta）を変えたら上げる。上げると、PC は株価を取り直す
PRICES_SCHEMA_VERSION = 1

# prices.db に入る 4 表
PRICE_TABLES: frozenset[str] = frozenset(
    {
        "price_fetch_runs",
        "price_selections",
        "price_bars",
        "price_api_calls",
    }
)

# 版を持つ表。1 行だけ（id = 1）
_META_TABLE = "prices_meta"

# 子の表から先に消す順（外部キーの向き）
_DROP_ORDER = ("price_api_calls", "price_bars", "price_selections", "price_fetch_runs")


def _tables() -> list[Table]:
    """models の 4 表（作る順。親の price_fetch_runs が先）。"""
    return [
        table
        for table in Base.metadata.sorted_tables
        if table.schema == PRICES_SCHEMA and table.name in PRICE_TABLES
    ]


def _table_exists(conn: Connection, name: str) -> bool:
    row = conn.execute(
        text(f"SELECT 1 FROM {PRICES_SCHEMA}.sqlite_master WHERE type = 'table' AND name = :name"),
        {"name": name},
    ).first()
    return row is not None


def _read_version(conn: Connection) -> int | None:
    """版の表の値。表が無い・行が無いなら None。"""
    if not _table_exists(conn, _META_TABLE):
        return None
    row = conn.execute(text(f"SELECT version FROM {PRICES_SCHEMA}.{_META_TABLE} WHERE id = 1")).first()
    return None if row is None else int(row[0])


def _drop_all(conn: Connection) -> None:
    for name in _DROP_ORDER:
        conn.execute(text(f"DROP TABLE IF EXISTS {PRICES_SCHEMA}.{name}"))
    conn.execute(text(f"DROP TABLE IF EXISTS {PRICES_SCHEMA}.{_META_TABLE}"))


def _create_all(conn: Connection) -> None:
    Base.metadata.create_all(conn, tables=_tables(), checkfirst=True)
    conn.execute(
        text(
            f"CREATE TABLE IF NOT EXISTS {PRICES_SCHEMA}.{_META_TABLE} "
            "(id INTEGER NOT NULL PRIMARY KEY CHECK (id = 1), version INTEGER NOT NULL)"
        )
    )


def ensure_prices_schema(engine: Engine) -> bool:
    """4 表と版の表（`prices.prices_meta`）を作る。版が違えば全部を消して作り直し、True を返す。

    - 版が今の版と同じ: 足りない表だけ作る（False）
    - 版の表が無いのに 4 表のどれかがある・版が違う: 全部を消して作り直す（True。取り直しが要る）
    - 何も無い（初回）: 作るだけ（False。消した物が無い）

    engine は build_engine で作ったもの（prices が ATTACH 済み）。
    """
    with engine.begin() as conn:
        version = _read_version(conn)
        if version == PRICES_SCHEMA_VERSION:
            _create_all(conn)
            return False
        recreated = version is not None or any(_table_exists(conn, name) for name in PRICE_TABLES)
        _drop_all(conn)
        _create_all(conn)
        conn.execute(text(f"DELETE FROM {PRICES_SCHEMA}.{_META_TABLE}"))
        conn.execute(
            text(f"INSERT INTO {PRICES_SCHEMA}.{_META_TABLE} (id, version) VALUES (1, :version)"),
            {"version": PRICES_SCHEMA_VERSION},
        )
        return recreated
