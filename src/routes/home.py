"""ホーム画面（`/`）。"""

from collections.abc import Callable

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from src.analysis.judgement import Verdict
from src.market.candidate_list import candidate_counts
from src.market.performance_inputs import load_brake
from src.routes.common import templates
from src.samples.scenarios import SAMPLE_CANDIDATE_COUNTS, get_scenario
from src.storage.ask_scenes import load_ask_scenes
from src.storage.deps import get_db_session
from src.storage.judged_rows import load_all_judged_rows
from src.storage.portfolio import build_portfolio_snapshot
from src.view.home import HomeView, build_home

router = APIRouter()


def _optional[T](session: Session, load: Callable[[], T]) -> T | None:
    """1 つの節だけが使う値。読めなくても、ホームは出す。"""
    try:
        return load()
    except SQLAlchemyError:
        session.rollback()
        return None


def _home_view(session: Session) -> HomeView:
    snapshot = build_portfolio_snapshot(session)
    return build_home(
        snapshot,
        brake_behind=_optional(session, lambda: load_brake(session).verdict is Verdict.MET) or False,
        candidates=_optional(session, lambda: candidate_counts(session)),
        ask_scenes=_optional(session, lambda: load_ask_scenes(session, snapshot.holdings)) or (),
        judged=_optional(session, lambda: load_all_judged_rows(session, snapshot.holdings)),
    )


@router.get("/", response_class=HTMLResponse)
def home(
    request: Request,
    scenario: str | None = None,
    session: Session = Depends(get_db_session),
) -> HTMLResponse:
    """ホーム画面。既定は DB の実データ。?scenario= 指定時だけダミー表示
    （デザイン検証用。一覧は samples/scenarios.py）。ダミー表示に実データを混ぜない。"""
    if scenario is None:
        view = _home_view(session)
    else:
        try:
            snapshot = get_scenario(scenario)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="そのシナリオはありません") from exc
        view = build_home(snapshot, candidates=SAMPLE_CANDIDATE_COUNTS)
    return templates.TemplateResponse(request=request, name="home.html", context={"view": view})
