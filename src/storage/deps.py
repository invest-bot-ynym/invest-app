"""FastAPI ルートへ渡すセッションの供給口。エンジンはプロセスで1つを遅延生成。

import しただけでは DB に触れない（TestClient がアプリを import するだけで
ファイルを作らせないため）。テストは app.dependency_overrides でこの関数を
差し替える（tests/conftest.py の app_db）。
"""

from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from src.storage.engine import build_engine, build_session_factory
from src.storage.prices_schema import ensure_prices_schema


@lru_cache(maxsize=1)
def shared_engine() -> Engine:
    """プロセスで 1 つのエンジン。作るときに prices.db の表を確かめる（無ければ作る・版が違えば作り直す）。

    prices.db は取り直せるキャッシュで alembic の鎖を持たないため、migration では作られない。
    ブラウザ（Pyodide）は alembic を動かさないので、起動の経路のここで作る（P3 判断 1）。
    """
    engine = build_engine()
    ensure_prices_schema(engine)
    return engine


def get_db_session() -> Iterator[Session]:
    factory = build_session_factory(shared_engine())
    with factory() as session:
        yield session
