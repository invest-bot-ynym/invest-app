"""記録の画面（`/history`）。"""

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from src.domain.history import HistorySnapshot
from src.market.performance_inputs import load_performance
from src.routes.common import templates
from src.samples.history_scenarios import get_history_scenario
from src.storage.deps import get_db_session
from src.storage.history_source import build_history_snapshot
from src.view.history import PERFORMANCE_LINE, build_history, history_tickers
from src.view.performance import record_line

router = APIRouter()


@router.get("/history", response_class=HTMLResponse)
def history(
    request: Request,
    ticker: str = "all",
    scenario: str | None = None,
    session: Session = Depends(get_db_session),
) -> HTMLResponse:
    """記録の画面。既定は DB の実データ（4b B6。回答のあるプロンプト1件＝1行）。
    ?scenario= 指定時だけサンプル（ホーム・保有一覧と同じ規則）。
    ticker / scenario とも未知の値は 404（開発用の切替なので黙って既定へ落とさない）。
    表が無い（マイグレーション未適用）ときは ERROR 状態で出す。"""
    if scenario is None:
        try:
            snapshot = build_history_snapshot(
                session, now=datetime.now(UTC).replace(tzinfo=None)
            )
        except SQLAlchemyError:
            session.rollback()
            snapshot = HistorySnapshot(is_sample=False, readable=False)
    else:
        try:
            snapshot = get_history_scenario(scenario)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="そのシナリオはありません") from exc

    if ticker != "all" and ticker not in history_tickers(snapshot):
        raise HTTPException(status_code=404, detail="そのティッカーはありません")

    # サンプルの画面には実データの成績を混ぜない
    performance_line = PERFORMANCE_LINE
    if scenario is None:
        try:
            performance_line = record_line(load_performance(session))
        except SQLAlchemyError:
            session.rollback()

    return templates.TemplateResponse(
        request=request,
        name="history.html",
        context={
            "view": build_history(
                snapshot,
                ticker=ticker,
                query=dict(request.query_params),
                performance_line=performance_line,
            )
        },
    )
