"""ホーム画面（`/`）。"""

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from src.analysis.judgement import Verdict
from src.market.candidate_list import candidate_counts
from src.market.performance_inputs import load_brake
from src.routes.common import templates
from src.samples.scenarios import SAMPLE_CANDIDATE_COUNTS, get_scenario
from src.storage.ask_scenes import AskScene, load_ask_scenes
from src.storage.deps import get_db_session
from src.storage.portfolio import build_portfolio_snapshot
from src.storage.rule_changes_repo import list_rule_changes
from src.view.home import HOME_RULE_CHANGE_LIMIT, build_home

router = APIRouter()


@router.get("/", response_class=HTMLResponse)
def home(
    request: Request,
    scenario: str | None = None,
    session: Session = Depends(get_db_session),
) -> HTMLResponse:
    """ホーム画面。既定は DB の実データ。?scenario= 指定時だけダミー表示
    （デザイン検証用。一覧は samples/scenarios.py）。"""
    brake_behind = False
    candidates = None
    ask_scenes: tuple[AskScene, ...] = ()
    if scenario is None:
        snapshot = build_portfolio_snapshot(session)
        try:
            brake_behind = load_brake(session).verdict is Verdict.MET
        except SQLAlchemyError:
            session.rollback()  # 売買の記録が読めなくても、ホームは出す
        try:
            candidates = candidate_counts(session)
        except SQLAlchemyError:
            session.rollback()  # 候補の表が読めなくても、ホームは出す
        try:
            ask_scenes = load_ask_scenes(session, snapshot.holdings)
        except SQLAlchemyError:
            session.rollback()  # AI の記録が読めなくても、ホームは出す
        # ダミー表示に実データの記録を混ぜない（CLAUDE.md）
        try:
            changes = list_rule_changes(session, limit=HOME_RULE_CHANGE_LIMIT)
        except SQLAlchemyError:
            # 記録だけが読めない典型は、マイグレーション未適用で
            # テーブルが無いとき。そのために資産額まで隠さない
            changes = None
    else:
        try:
            snapshot = get_scenario(scenario)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="そのシナリオはありません") from exc
        changes = ()
        candidates = SAMPLE_CANDIDATE_COUNTS

    return templates.TemplateResponse(
        request=request,
        name="home.html",
        context={
            "view": build_home(
                snapshot,
                current_path="/",
                rule_changes=changes,
                brake_behind=brake_behind,
                candidates=candidates,
                ask_scenes=ask_scenes,
            ),
            "scenario": scenario,
        },
    )
