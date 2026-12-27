"""market と personal の 2 系統の Alembic を動かす・版を調べる。

market.db は `alembic/`（版の表 alembic_version）、personal.db は `alembic_personal/`
（版の表 alembic_version_personal。personal.db の中にある）が担当する。
株価の prices.db は Alembic の鎖を持たず、`prices_schema.ensure_prices_schema` が作る。
"""

import sys
import tempfile
from pathlib import Path

from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from alembic import command
from src.storage.config import PERSONAL_SCHEMA

# 旧 1 ファイル構成の最後の版（alembic/legacy_versions の head）。
# 旧本番の DB かどうかの判定に使う。新しい系統の版ではない
LEGACY_HEAD = "c5a9ba167311"

PERSONAL_VERSION_TABLE = "alembic_version_personal"
_ROOT = Path(__file__).resolve().parents[2]
_INI = _ROOT / "alembic.ini"


LEGACY_DB_NAME = "app.db"
_SQLITE_DRIVER_PREFIX = "sqlite"
# Config.attributes の印。True なら env.py が旧 app.db の判定を飛ばす（split_db だけが使う）
ALLOW_LEGACY_SIBLING_ATTRIBUTE = "allow_legacy_sibling"


class LegacyLayoutError(Exception):
    """旧 1 ファイルの app.db だけがあり、market.db がまだ無い。空の DB を作らず止める。"""


def _sqlite_file_path(url: str) -> Path | None:
    """sqlite のファイルの URL からパスを取り出す。それ以外（メモリ・sqlite でない・読めない）は None。"""
    try:
        parsed = make_url(url)
    except ArgumentError:
        return None
    database = parsed.database
    if not parsed.drivername.startswith(_SQLITE_DRIVER_PREFIX) or not database:
        return None
    if database == ":memory:" or database.startswith("file:"):
        return None
    return Path(database)


def legacy_db_needing_split(market_url: str) -> Path | None:
    """旧 1 ファイル構成のまま新しい構成を始めようとしているとき、旧 app.db のパスを返す。

    当たるのは次の 2 つ。
    - market の隣に旧 app.db があり、market のファイルが無い（または 0 バイト）
    - market の URL が app.db 自身（中身つき）を指す（隣に personal.db を作ると食い違うため）
    それ以外（sqlite のファイルでない・メモリ・app.db が無い・market が中身つきで在る）は None。
    ⚠ 判定はファイルを作らない（読むだけ）。接続より前に呼ぶこと。
    """
    market_path = _sqlite_file_path(market_url)
    if market_path is None:
        return None
    if market_path.name.lower() == LEGACY_DB_NAME:
        # URL が app.db 自身。中身が無い（まだ無い・0 バイト）なら分ける対象が無い
        try:
            return market_path if market_path.stat().st_size > 0 else None
        except OSError:
            return None
    app_db = market_path.with_name(LEGACY_DB_NAME)
    if not app_db.is_file():
        return None
    try:
        market_has_content = market_path.stat().st_size > 0
    except FileNotFoundError:
        market_has_content = False
    return None if market_has_content else app_db


def legacy_layout_message(app_db: Path) -> str:
    return (
        f"旧い 1 ファイルの DB（{app_db}）があり、market.db がまだありません。"
        "先に tools/split_db.py で market.db と personal.db に分けてください"
        "（README の「DB は 2 ファイルです」の節）。空の DB を作らないよう、ここで止めました"
    )


def raise_if_legacy_layout(market_url: str) -> None:
    """env.py の online 実行の先頭で呼ぶ。当たれば LegacyLayoutError（接続しない＝ファイルを作らない）。"""
    app_db = legacy_db_needing_split(market_url)
    if app_db is not None:
        raise LegacyLayoutError(legacy_layout_message(app_db))


def _config(
    section: str,
    market_url: str | None,
    personal_path: Path | None,
    *,
    allow_legacy_sibling: bool = False,
) -> Config:
    cfg = Config(str(_INI), ini_section=section)
    if market_url is not None:
        # ini の補間で % が解釈されないよう二重にする
        cfg.set_main_option("sqlalchemy.url", market_url.replace("%", "%%"))
    if personal_path is not None:
        cfg.attributes["personal_path"] = personal_path
    if allow_legacy_sibling:
        cfg.attributes[ALLOW_LEGACY_SIBLING_ATTRIBUTE] = True
    return cfg


def upgrade_all(
    market_url: str,
    personal_path: Path,
    *,
    allow_legacy_sibling: bool = False,
    prices_path: Path | None = None,
    ensure_prices: bool = True,
    personal_target: str = "head",
) -> None:
    """market・personal の順に head まで上げ、そのあと prices.db の表を作る（`ensure_prices_schema`）。

    旧 app.db だけがある場所では LegacyLayoutError で止まる（allow_legacy_sibling=True なら判定を飛ばす。
    split_db が app.db の隣に新しい DB を作るときだけ使う）。
    prices_path 省略時は PRICES_DB_PATH（無ければ data/private/prices.db）。
    ensure_prices=False なら prices.db に触れない（split_db は株価の表を作らない）。
    personal_target は personal を上げる先の版（既定は head。旧い形の DB を作る道具〔P0 の測定・split_db〕だけが変える）。
    ⚠ alembic の 2 系統は prices.db を扱わない（env.py は prices を空のメモリ DB として付けるだけ）。
    """
    command.upgrade(
        _config("alembic", market_url, personal_path, allow_legacy_sibling=allow_legacy_sibling),
        "head",
    )
    command.upgrade(
        _config("personal", market_url, personal_path, allow_legacy_sibling=allow_legacy_sibling),
        personal_target,
    )
    if not ensure_prices:
        return
    from src.storage.engine import build_engine
    from src.storage.prices_schema import ensure_prices_schema

    engine = build_engine(market_url, personal_path=personal_path, prices_path=prices_path)
    try:
        ensure_prices_schema(engine)
    finally:
        engine.dispose()


def downgrade_personal(personal: Path, revision: str) -> None:
    """personal を `revision` まで下げる。market の DB と prices には触れない。

    env.py は market の接続に personal を ATTACH するので、使い捨ての market を渡す
    （渡さないと、既定の data/private/market.db を開いてしまう）。
    """
    with tempfile.TemporaryDirectory(prefix="personal-downgrade-", ignore_cleanup_errors=True) as work:
        market_url = f"sqlite:///{(Path(work) / 'market.db').as_posix()}"
        command.downgrade(_config("personal", market_url, personal), revision)


def current_heads(engine: Engine) -> tuple[str | None, str | None]:
    """（market の現在の版, personal の現在の版）。まだ無ければ None。

    engine は build_engine で作ったもの（personal が ATTACH 済み）。
    """
    with engine.connect() as conn:
        market = MigrationContext.configure(conn).get_current_revision()
        personal = MigrationContext.configure(
            conn,
            opts={
                "version_table": PERSONAL_VERSION_TABLE,
                "version_table_schema": PERSONAL_SCHEMA,
            },
        ).get_current_revision()
    return market, personal


def _head(section: str) -> str:
    head = ScriptDirectory.from_config(_config(section, None, None)).get_current_head()
    if head is None:
        raise RuntimeError(f"{section} の版が 1 つも無い")
    return head


def expected_heads() -> tuple[str, str]:
    """（market の head, personal の head）。コードの側が期待する版。"""
    return _head("alembic"), _head("personal")


def main() -> int:
    """`python -m src.storage.migrate`: market・personal の 2 つを head まで上げ、prices.db の表も作る（PC の帯と README が案内する入口）。

    ⚠ `python -m alembic upgrade head` は market の系統（alembic.ini の [alembic]）しか上げない。
    personal は別の系統（[personal]・`alembic -n personal`）なので、両方を上げるこの入口を案内する。
    DB の場所は `DATABASE_URL`・`PERSONAL_DB_PATH`・`PRICES_DB_PATH`（無ければ data/private/ の既定）。
    """
    from src.storage.config import database_url, personal_db_path

    try:
        upgrade_all(database_url(), personal_db_path())
    except LegacyLayoutError as error:
        print(str(error), file=sys.stderr)
        return 1
    market, personal = expected_heads()
    print(f"market（{market}）と personal（{personal}）を最新の版にしました（prices.db の表も確認済み）")
    return 0


if __name__ == "__main__":
    # `python -m` ではこのファイルが `__main__` として読まれ、alembic の env.py が import する
    # `src.storage.migrate` とは別のモジュールになる（LegacyLayoutError も別のクラス）。
    # そのままだと env.py が投げた例外を main の except で受け損ねてトレースバックが出るので、
    # import した側の main を呼ぶ（2026-12-09 に release-tester が見つけた）
    from src.storage.migrate import main as _main

    raise SystemExit(_main())
