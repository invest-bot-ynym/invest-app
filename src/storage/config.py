"""保存層の設定。接続文字列は環境変数で差し替え可能にする。

DB は公開情報の market.db と、個人データの personal.db の 2 ファイルに分ける
（docs/specs/2026-11-06-free-hosting-redesign.md 4-4）。personal.db は
`ATTACH DATABASE ... AS personal` で market の接続に付ける。

株価の日足（取り直せるキャッシュ）は、第 3 の DB の prices.db に分ける
（`ATTACH DATABASE ... AS prices`。docs/plans/2026-12-12-browser-runtime-p3.md 判断 1）。
"""

import os
from pathlib import Path

DEFAULT_DATABASE_URL = "sqlite:///data/private/market.db"
DEFAULT_PERSONAL_DB_PATH = "data/private/personal.db"
DEFAULT_PRICES_DB_PATH = "data/private/prices.db"
# personal.db を ATTACH するときの名前。個人データの表はこのスキーマに置く
PERSONAL_SCHEMA = "personal"
# prices.db を ATTACH するときの名前。株価の 4 表（取り直せるキャッシュ）はこのスキーマに置く
PRICES_SCHEMA = "prices"


def database_url() -> str:
    """市場データの接続文字列を返す。DATABASE_URL が空・未設定なら既定の SQLite。"""
    return os.environ.get("DATABASE_URL") or DEFAULT_DATABASE_URL


def personal_db_path() -> Path:
    """個人データのファイルの場所。PERSONAL_DB_PATH が空・未設定なら既定。"""
    return Path(os.environ.get("PERSONAL_DB_PATH") or DEFAULT_PERSONAL_DB_PATH)


def prices_db_path() -> Path:
    """株価の DB のファイルの場所。PRICES_DB_PATH が空・未設定なら既定。"""
    return Path(os.environ.get("PRICES_DB_PATH") or DEFAULT_PRICES_DB_PATH)
