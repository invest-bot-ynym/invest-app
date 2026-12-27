"""複数のルートのファイルが使うもの（テンプレート・エンジンの取得・版の突き合わせ・銘柄の引き当て）。

`src/app.py` の分割（P1 Task 2）で移した。`current_engine()` は `app.dependency_overrides` を読むが、
`src/app.py` を import すると循環するので、`bind_app` で登録されたアプリを見る。
"""

import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.templating import Jinja2Templates
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from src.browser.runtime import DEFAULT_STATIC_PREFIX, STATIC_PREFIX_ENV, is_browser
from src.storage.deps import get_db_session
from src.storage.instruments_repo import StoredInstrument, list_instruments
from src.storage.migration_state import MigrationState, MigrationStatus
from src.view.data_status import SOURCE_URL, current_data_status

SRC_DIR = Path(__file__).resolve().parent.parent

templates = Jinja2Templates(directory=SRC_DIR / "templates")
# 帯は base.html が全画面で読む。lifespan を通らない経路（ユニットテストの
# TestClient など）でも参照されるので、既定を先に置いておく
templates.env.globals["migration_notice"] = None
# 静的ファイルの参照の前置き。PC のサーバーは "/static"（`app.mount` と同じ）。ブラウザの一式は
# ビルドが版ごとの場所（`b/<build_id>/static`）を環境変数で渡す（P1 Task 5）。import 時に 1 度だけ読む。
# 環境変数を読むのはブラウザの中（INVESTMENT_DASHBOARD_RUNTIME=browser）のときだけ（PC のサーバーの動きを変えない）
templates.env.globals["static_prefix"] = (
    (os.environ.get(STATIC_PREFIX_ENV) if is_browser() else None) or DEFAULT_STATIC_PREFIX
)
# ブラウザで動くときだけ出す部品（資料室の「保存と端末」へのリンク。P2 Task 9）の判定。
# 関数のまま渡し、描くたびに環境変数を読む（PC のサーバーでは常に False）
templates.env.globals["is_browser"] = is_browser
# 公開データの状態の知らせ（`_data_status.html`）と財務データの出典（`_data_source.html`。P3 Task 10）。
# 知らせの材料は描くたびに取る（ブラウザの中で公開データを置いてあるときだけ値が返り、PC のサーバーでは常に None）
templates.env.globals["current_data_status"] = current_data_status
templates.env.globals["data_source_url"] = SOURCE_URL

_bound_app: FastAPI | None = None


def bind_app(app: FastAPI) -> None:
    """`current_engine()` が `dependency_overrides` を読むアプリを登録する（src/app.py が app 作成の直後に呼ぶ）。"""
    global _bound_app
    _bound_app = app


def current_engine() -> Engine:
    """いま実際に使われているエンジンを返す。

    ⚠ **`shared_engine()` を直接見ない。**テストは `dependency_overrides` で
    セッションを差し替えるので、そこを無視すると**本物の `data/private/app.db`**
    を検査してしまう（`tests/conftest.py` の「本物のDBに触れない」約束に反する）。
    ⚠ **それに、いま失敗した DB と違う DB を検査したら案内の文面が嘘になる。**
    2026-09-15 の Codex レビューで指摘され、テストが実 DB の状態に依存して
    通っていたことも分かった（実際、手元の DB は head より2つ古かった）。

    起動時（lifespan）は差し替えが無いので `shared_engine()` と同じ結果になる。
    """
    if _bound_app is None:
        raise RuntimeError("アプリが登録されていない（src.routes.common.bind_app を先に呼ぶ）")
    provider = _bound_app.dependency_overrides.get(get_db_session, get_db_session)
    generator = provider()
    try:
        bind = next(generator).get_bind()
    finally:
        generator.close()
    if not isinstance(bind, Engine):
        raise TypeError(f"Session に Engine 以外が束ねられている: {bind!r}")
    return bind


def _check_both_systems(engine: Engine) -> MigrationState:
    """market と personal の 2 系統の版を突き合わせる。どちらかがずれていれば、そのずれた状態を返す。

    market（alembic_version）はこれまでの `check_migrations` が見る。
    personal（alembic_version_personal）は `expected_heads()` の personal 側と比べる。

    ⚠ alembic を読む部品は関数の中で import する。ブラウザの中（Pyodide）では alembic を読まないので、
    この関数はブラウザでは呼ばれない（`src/app.py` は `schema_heads` で確かめる）。
    """
    from src.storage.migrate import current_heads, expected_heads
    from src.storage.migration_check import check_migrations

    state = check_migrations(engine)
    if state.status is not MigrationStatus.OK:
        return state
    _, personal_current = current_heads(engine)
    _, personal_head = expected_heads()
    if personal_current == personal_head:
        return state
    if personal_current is None:
        return MigrationState(MigrationStatus.UNAPPLIED, None, personal_head)
    return MigrationState(MigrationStatus.UNAPPLIED, personal_current, personal_head)


def _data_id() -> str | None:
    """ブラウザの中で公開データを置いてあるときの、その版。それ以外は None。"""
    if not is_browser():
        return None
    from src.browser import market_entry

    return market_entry.current_data_id() or None


def _instrument_by_ticker(session: Session, ticker: str) -> StoredInstrument | None:
    """ティッカー一致の銘柄を1件返す（区分・状態は問わない。無ければ None）。"""
    return next((i for i in list_instruments(session) if i.ticker == ticker), None)
