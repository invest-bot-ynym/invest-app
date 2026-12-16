"""エンジンとセッションの組み立て。接続先は config を通す。"""

from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from src.storage.config import (
    PERSONAL_SCHEMA,
    PRICES_SCHEMA,
    database_url,
    personal_db_path,
    prices_db_path,
)

__all__ = ["PERSONAL_SCHEMA", "PRICES_SCHEMA", "build_engine", "build_session_factory"]


def build_engine(
    url: str | None = None,
    *,
    personal_path: Path | None = None,
    prices_path: Path | None = None,
) -> Engine:
    """エンジンを作る。url 省略時は設定（DATABASE_URL）に従う。

    接続のたびに personal.db を `personal`、prices.db を `prices` として ATTACH する
    （省略時はそれぞれ PERSONAL_DB_PATH・PRICES_DB_PATH）。パスはバインド変数で渡す。
    """
    personal_file = str(personal_path or personal_db_path())
    prices_file = str(prices_path or prices_db_path())
    engine = create_engine(url or database_url(), connect_args={"timeout": 30})

    @event.listens_for(engine, "connect")
    def _attach_databases(dbapi_connection: Any, _record: Any) -> None:
        # prices.db の親フォルダが無いと ATTACH が失敗するので、先に作る
        Path(prices_file).parent.mkdir(parents=True, exist_ok=True)
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute(f"ATTACH DATABASE ? AS {PERSONAL_SCHEMA}", (personal_file,))
            cursor.execute(f"ATTACH DATABASE ? AS {PRICES_SCHEMA}", (prices_file,))
        finally:
            cursor.close()

    return engine


def build_session_factory(engine: Engine) -> sessionmaker[Session]:
    """セッションファクトリを作る。呼び出し側で with を使って閉じる。"""
    return sessionmaker(bind=engine)
