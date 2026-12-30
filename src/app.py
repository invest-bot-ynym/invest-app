"""ホーム画面のアプリ本体。ルーティングだけを持ち、計算はここに書かない。

Phase 1 はダミーデータで動かす。DB にも外部 API にも繋がない。

ルートは `src/routes/` の APIRouter に分けてあり、ここでは組み立て（ミドルウェア・lifespan・
例外ハンドラ・router の登録）だけを持つ。
"""

import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal, TypedDict, assert_never

from fastapi import FastAPI, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import (
    HTMLResponse,
    PlainTextResponse,
    Response,
)
from fastapi.staticfiles import StaticFiles
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

from src.browser.runtime import is_browser
from src.request_origin import CROSS_SITE_TEXT, is_cross_site_request
from src.routes import (
    ask,
    candidates,
    common,
    compare,
    filings,
    history,
    holdings,
    home,
    inputs,
    instruments,
    market,
    performance,
    positions,
    prompts,
    screening,
    settings,
    signals,
    thesis,
)
from src.routes.common import _check_both_systems, current_engine, templates
from src.storage import schema_heads
from src.storage.config import database_url
from src.storage.migration_state import MigrationState, MigrationStatus
from src.view.migration_notice import build_migration_notice
from src.view.nav import FrameView, Tab
from src.view.system_notice import SystemNotice, SystemState

BASE_DIR = Path(__file__).resolve().parent
logger = logging.getLogger(__name__)

# ⚠ alembic は、ブラウザの中（Pyodide。`INVESTMENT_DASHBOARD_RUNTIME=browser`）では読まない。
# 使う関数の中で import する（P1 Task 3）。PC のサーバーの動きは変えない。


def check_migrations(engine: Engine) -> MigrationState:
    """market の版をコードの head と突き合わせる（alembic を使う `migration_check` へ渡すだけ）。

    ⚠ モジュールの関数にしてあるのは、alembic を import 時に読まないため（ブラウザでは呼ばれない）と、
    試験が `src.app.check_migrations` を差し替えるため。
    """
    from src.storage.migration_check import check_migrations as _check

    return _check(engine)


def _legacy_state() -> MigrationState | None:
    """旧 1 ファイルの app.db だけがある場所なら LEGACY_SPLIT_NEEDED を返す。

    ⚠ DB に接続しない（空のファイルを作らない）。
    ブラウザでは旧 app.db が無いので、`migrate`（alembic）を読まずに None を返す。
    """
    if is_browser():
        return None
    from src.storage.migrate import legacy_db_needing_split

    if legacy_db_needing_split(database_url()) is None:
        return None
    return MigrationState(MigrationStatus.LEGACY_SPLIT_NEEDED, None, None)


def _browser_state(engine: Engine) -> MigrationState:
    """ブラウザでの版の確認。alembic を使わず、期待する版（環境変数）と SQL で突き合わせる。"""
    return schema_heads.check_against(engine, schema_heads.expected_from_env())


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """起動時に一度だけ、DB の版とコードの head を突き合わせる。

    ⚠ **ここでしか検出できない。**e2e は毎回マイグレーション済みの一時 DB を作るので、
    未適用のまま動いている状態を構造的に再現しない。

    ⚠ **起動は止めない。**帯を出して人に知らせる（2026-09-15 ynym 裁定）。
    止めるとダミー表示（?scenario=）まで見られなくなる。

    ⚠ **import 時ではなく起動時に呼ぶ。**TestClient はアプリを import するだけでは
    lifespan を走らせないので、ユニットテストが実 DB に触れることはない
    （`with TestClient(app)` と書いたときだけ走る。storage/deps.py の約束）。
    """
    try:
        # ⚠ 旧 app.db だけがある場所なら、接続せずに知らせる
        # （SQLite は接続した時点で空の market.db を作るので、接続の後では次の起動で気づけない）
        legacy_state = _legacy_state()
        if legacy_state is not None:
            state = legacy_state
        else:
            engine = current_engine()
            if is_browser():
                # ブラウザは alembic を読まない。2 系統とも SQL で期待の版と照らす
                state = _browser_state(engine)
            else:
                state = _check_both_systems(engine)
    except Exception:
        # ⚠ **ここで落とすと起動そのものが止まる**（DATABASE_URL が不正・
        # ドライバ未導入など）。「起動は止めない／読めない状態は通知する」という
        # 目的と正反対になり、ダミー表示まで開けなくなる（2026-09-15 の指摘）
        state = MigrationState(MigrationStatus.UNKNOWN, None, None)
    templates.env.globals["migration_notice"] = build_migration_notice(state)
    yield


app = FastAPI(title="investment-dashboard", lifespan=lifespan)
# current_engine() が dependency_overrides を読むアプリを登録する（routes/common.py）
common.bind_app(app)


@app.middleware("http")
async def block_legacy_layout(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """plain で旧 app.db だけの場所なら、DB に接続する前に案内（503）を返す。/static は通す。

    ⚠ SQLite は接続しただけで空のファイルを作る。画面を開くたびに 0 バイトの market.db・personal.db ができ、
    split_db の邪魔になる。例外が出てから案内する db_not_ready では遅いので、ここで先に止める。
    判定はファイルを作らず、毎リクエスト stat 数回で済む（`legacy_db_needing_split`）。
    """
    if not request.url.path.startswith("/static/"):
        state = _legacy_state()
        if state is not None:
            return _db_not_ready_response(request, state)
    return await call_next(request)


@app.middleware("http")
async def reject_cross_site(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """別のサイトからの状態を変える送信を断る（CSRF。C1 Task 9）。判定は src/request_origin.py。"""
    if is_cross_site_request(request.method, request.headers, request.headers.get("host")):
        return PlainTextResponse(CROSS_SITE_TEXT, status_code=403)
    return await call_next(request)


# ブラウザの中では /static を使わない（配る一式に static を入れず、画面は static_prefix の絶対 URL から読む）。
# PC のサーバーは今までどおり /static を配る
if not is_browser():
    app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")


# 開けない画面のタブ。道筋の先頭の語で決める（どれでもなければホーム）
_PATH_TABS: dict[str, Tab] = {
    "holdings": Tab.STOCKS,
    "screening": Tab.PICKS,
    "history": Tab.RECORDS,
    "performance": Tab.RECORDS,
    "signals": Tab.RECORDS,
    "settings": Tab.SETTINGS,
    "system": Tab.SETTINGS,
    "ask": Tab.ASK,
}


def _tab_for_path(path: str) -> Tab:
    return _PATH_TABS.get(path.lstrip("/").split("/", 1)[0], Tab.HOME)


class DbNotReadyView(TypedDict):
    """DB を読めないときの画面に渡すもの。見出しとメニューは base.html が view.frame で読む。"""

    frame: FrameView
    notice: SystemNotice
    # 通知が示している案内の性質。文面の出し分けに使う。
    # ⚠ **二値にしない**（2026-09-15 の Verification 指摘）。「通知が出る」と
    # 「手順を踏めば直る」は別物で、FOREIGN は通知が出るのに upgrade では直らない。
    # 畳むと「上の手順」と言いながら、その手順がどこにも無い画面になる。
    #   "steps" ＝ upgrade head を実行すれば直る（UNAPPLIED / UNKNOWN）
    #   "check" ＝ 実行する手順ではなく、確かめることがある（FOREIGN）
    #   "none"  ＝ 手順では直らない（マイグレーションは正常＝別の障害）
    guidance: Literal["steps", "check", "none"]


def _guidance_for(status: MigrationStatus) -> Literal["steps", "check", "none"]:
    """その状態で人に何ができるかを返す。

    ⚠ **`build_migration_notice` と対で読む。**あちらが「何を伝えるか」、
    ここが「**画面がどこまで断定してよいか**」。

    ⚠ **分ける軸は「通知が手順を含むか」ではなく「その手順で直ると確認できたか」**
    （2026-09-15 の Verification 3周目。ここを2度取り違えた）:

    - `UNAPPLIED` だけが **"steps"**。版が古いと確認できていて、`upgrade head` で直る
    - `UNKNOWN` は **"check"**。通知は `upgrade head` を勧めるが、**そもそも何も
      確認できていない**（接続不能・ロックが典型で、upgrade では解消しない）。
      ⚠ **勧めること自体は正しい。「実行すれば表示できる」と断定するのが誤り。**
    - `FOREIGN` も **"check"**。未知の版に対しては upgrade の実行自体が失敗する
    - `LEGACY_SPLIT_NEEDED` も **"check"**。upgrade は止まる（split_db で分けるのが先）
    - ブラウザでは、版が合わない・確かめられないときは全部 **"check"**。実行する手順が無い（通知は再読み込みを案内する）
    """
    if is_browser() and status is not MigrationStatus.OK:
        return "check"
    match status:
        case MigrationStatus.OK:
            return "none"
        case MigrationStatus.UNAPPLIED:
            return "steps"
        case (
            MigrationStatus.UNKNOWN
            | MigrationStatus.FOREIGN
            | MigrationStatus.LEGACY_SPLIT_NEEDED
        ):
            return "check"
        case _ as unreachable:
            # MigrationStatus を足したらここで mypy が落ちる
            assert_never(unreachable)


@app.exception_handler(SQLAlchemyError)
async def db_not_ready(request: Request, exc: SQLAlchemyError) -> HTMLResponse:
    """DB を読めないときは 500 ではなく、何をすればいいかを出す。

    ⚠ **帯だけでは足りないので足した**（2026-09-15 実機で判明）。
    マイグレーションが未適用だと `/`・`/holdings`・`/settings` は
    `no such table` で 500 になり、**帯が描かれる前に落ちる**。
    ynym が最初に開くのはまさにその画面なので、帯だけでは目的を果たさない。

    ⚠ **握り潰すのではなく、状態を伝えて終わる。**推測値で画面を埋めない。
    ⚠ **原因を見ずに 503 へ束ねない**（2026-09-15 Codex レビュー）。
    IntegrityError・接続切断・ロックまで「設定が足りないだけ」と案内すると、
    存在しない手順を指してしまう。マイグレーションの状態で分ける。
    ⚠ **状態コードの違い**: 503＝手順（upgrade）を踏めば直る。
    500＝手順では直らない障害で、人がログを見るしかない。
    ⚠ **500 にするのは「マイグレーションは正常」と確認できたときだけ。**
    分からなかったときは 503 のまま扱う（下記）。
    ⚠ **元例外は必ずログへ残す。**画面には出さないので、ここで捨てると
    障害の手掛かりがどこにも残らない。
    """
    logger.warning("DB を読み出せません: %s", request.url.path, exc_info=exc)
    try:
        # 起動時に帯を出した後も、旧 app.db だけの場所では画面を開くたびに空の market.db が
        # できうる。その状態を「upgrade で直る」と案内しない（upgrade は止まる）
        state = _legacy_state() or (
            # ブラウザは alembic を読まず、lifespan と同じ schema_heads で決める
            _browser_state(current_engine())
            if is_browser()
            else check_migrations(current_engine())
        )
    except Exception:
        # ⚠ エラーページ自体を落とさない。
        # ⚠ **「分からない」を「マイグレーションは正常」へ倒さない。**
        # lifespan も同じ状況を UNKNOWN として帯に出すので、ここで別の結論を
        # 出すと、帯が upgrade を促しているのに本文が「手順では直らない」と
        # 言う画面になる（2026-09-15）
        logger.warning("マイグレーションの状態を確かめられません", exc_info=True)
        state = MigrationState(MigrationStatus.UNKNOWN, None, None)
    return _db_not_ready_response(request, state)


def _db_not_ready_response(request: Request, state: MigrationState) -> HTMLResponse:
    """マイグレーションの状態から「まだ読み出せません」の画面を作る（db_not_ready と旧構成の先回りが共有）。"""
    notice = build_migration_notice(state)
    # ⚠ **状態ごとに案内の性質が違う。**通知の有無だけで畳まない（DbNotReadyView）
    guidance = _guidance_for(state.status)
    view: DbNotReadyView = {
        "frame": FrameView(_tab_for_path(request.url.path), "お知らせ"),
        "notice": notice
        or SystemNotice(SystemState.ERROR, "保存したデータを読み出せませんでした"),
        "guidance": guidance,
    }
    return templates.TemplateResponse(
        request=request,
        name="db_not_ready.html",
        context={"view": view},
        # 500 は「マイグレーションは正常」と確認できたときだけ（＝別の障害）
        status_code=500 if guidance == "none" else 503,
    )


class NotFoundView(TypedDict):
    """画面の対象が無いときに渡すもの。見出しとメニューは base.html が view.frame で読む。"""

    frame: FrameView
    message: str


@app.exception_handler(StarletteHTTPException)
async def not_found(request: Request, exc: StarletteHTTPException) -> Response:
    """GET の 404 を、行き先のある画面で返す（ブラウザの殻は HTML でない応答を出せない）。

    ほかの状態コードと書き込みの 404 は既定のまま（書き込みの 404 は Worker が「別の端末で変更されていました」にする）。
    """
    if exc.status_code != 404 or request.method != "GET" or request.url.path.startswith("/static/"):
        return await http_exception_handler(request, exc)
    # ルートが文を付けていないとき（知らない URL など）の既定は "Not Found"
    message = "この画面はありません" if exc.detail == "Not Found" else exc.detail
    view: NotFoundView = {
        "frame": FrameView(_tab_for_path(request.url.path), "お知らせ", back_href="/"),
        "message": message,
    }
    return templates.TemplateResponse(
        request=request, name="not_found.html", context={"view": view}, status_code=404
    )


# 画面のルート。登録の順は今までの定義の順（P1 Task 2 で routes/ に分けた）
app.include_router(home.router)
app.include_router(holdings.router)
app.include_router(inputs.router)
app.include_router(prompts.router)
app.include_router(ask.router)
app.include_router(compare.router)
app.include_router(filings.router)
app.include_router(thesis.router)
app.include_router(settings.router)
app.include_router(instruments.router)
app.include_router(positions.router)
app.include_router(screening.router)
app.include_router(candidates.router)
app.include_router(market.router)
app.include_router(history.router)
app.include_router(performance.router)
app.include_router(signals.router)
