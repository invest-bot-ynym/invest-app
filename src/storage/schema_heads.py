"""alembic を使わない版の照合（ブラウザの中で使う）。

`migration_check.py`・`migrate.py` は alembic を読むので、ブラウザ（Pyodide）には持ち込まない。
ここは market と personal の版の表を SQL で読み、期待する版（ビルドが `schema_heads.json` に書く）と
突き合わせる。`migrate.current_heads` と同じ表を読む。

⚠ **例外は外へ出さない。**読めないときは `UNKNOWN`（「未適用」と断定しない。`migration_check` と同じ）。
⚠ 「未適用」と断定できるのは、実際に版の表を読めて、期待と違ったときだけ。
"""

import logging
import os

from sqlalchemy import Engine, text

from src.storage.config import PERSONAL_SCHEMA
from src.storage.migration_state import MigrationState, MigrationStatus

logger = logging.getLogger(__name__)

# 版の表。market は main の alembic_version、personal は ATTACH した personal の alembic_version_personal
# （`migrate.py` の current_heads と同じ）
_MARKET_TABLE = "alembic_version"
_PERSONAL_TABLE = "alembic_version_personal"

# 期待する版を渡す環境変数（カンマ区切り）。`browser/worker_entry.configure` が入れる
EXPECTED_HEADS_ENV = {
    "market": "INVESTMENT_DASHBOARD_EXPECTED_HEADS_MARKET",
    "personal": "INVESTMENT_DASHBOARD_EXPECTED_HEADS_PERSONAL",
}

_SYSTEMS = ("market", "personal")


def expected_from_env() -> dict[str, set[str]]:
    """環境変数（カンマ区切り）から、系統ごとの期待する版の集合を作る。未設定は空の集合。"""
    return {
        system: {
            part.strip()
            for part in os.environ.get(EXPECTED_HEADS_ENV[system], "").split(",")
            if part.strip()
        }
        for system in _SYSTEMS
    }


def _read_table(engine: Engine, schema: str, table: str) -> set[str]:
    """版の表の version_num を集合で返す。表が無ければ空の集合。読めなければ SQLAlchemyError。"""
    with engine.connect() as conn:
        exists = conn.execute(
            text(f"SELECT 1 FROM {schema}.sqlite_master WHERE type = 'table' AND name = :name"),
            {"name": table},
        ).first()
        if exists is None:
            return set()
        rows = conn.execute(text(f"SELECT version_num FROM {schema}.{table}")).all()
    return {str(row[0]) for row in rows}


def read_versions(engine: Engine) -> dict[str, set[str]]:
    """系統ごとに、DB に記録されている版を返す。表が無ければ空の集合。

    ⚠ 接続できないときは例外を出す（「表が無い」と「読めない」を呼び出し側で分けるため）。
    """
    return {
        "market": _read_table(engine, "main", _MARKET_TABLE),
        "personal": _read_table(engine, PERSONAL_SCHEMA, _PERSONAL_TABLE),
    }


def _joined(versions: set[str]) -> str | None:
    return ",".join(sorted(versions)) if versions else None


def check_against(engine: Engine, expected: dict[str, set[str]]) -> MigrationState:
    """market → personal の順に、DB の版が期待と等しいかを見る。⚠ 例外は外へ出さない。

    両方等しければ OK。最初に違った系統を「未適用」として返す
    （db_revision はその系統の実際の版、code_head は期待の版。複数あればソートしてカンマで結ぶ）。
    期待の版が空の系統があるとき（環境変数の入れ忘れ）は、DB を読まずに `UNKNOWN`。
    集合では違うのに、カンマで結んだ文字列が同じになるとき（版の文字列にカンマを含む）も `UNKNOWN`
    （`MigrationState(UNAPPLIED, x, x)` は作れないため）。
    """
    try:
        return _check_against(engine, expected)
    except Exception:
        # SQLAlchemyError に限らず、想定外の例外も「未適用」とは断定せず UNKNOWN にする
        logger.warning("DB 側の版を照合できませんでした", exc_info=True)
        return MigrationState(MigrationStatus.UNKNOWN, None, None)


def _check_against(engine: Engine, expected: dict[str, set[str]]) -> MigrationState:
    if any(not expected.get(system) for system in _SYSTEMS):
        logger.warning("期待する版が空の系統があります（環境変数の入れ忘れ）")
        return MigrationState(MigrationStatus.UNKNOWN, None, None)

    actual = read_versions(engine)
    for system in _SYSTEMS:
        want = expected[system]
        if actual[system] != want:
            db_revision, code_head = _joined(actual[system]), _joined(want)
            if db_revision == code_head:
                return MigrationState(MigrationStatus.UNKNOWN, None, None)
            return MigrationState(MigrationStatus.UNAPPLIED, db_revision, code_head)
    both = _joined(actual["market"])
    return MigrationState(MigrationStatus.OK, both, both)
