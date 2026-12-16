"""ホーム画面（`/`）。"""

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from src.domain.types import Classification, InstrumentStatus, SatelliteStrategy
from src.market.rotation_run import held_since
from src.routes.common import templates
from src.samples.scenarios import get_scenario
from src.storage.deps import get_db_session
from src.storage.instruments_repo import list_instruments
from src.storage.portfolio import build_portfolio_snapshot
from src.storage.rotation_snapshots_repo import latest_snapshot
from src.storage.rule_changes_repo import list_rule_changes
from src.view.home import HOME_RULE_CHANGE_LIMIT, build_home
from src.view.rotation import RotationCardView, build_rotation_card

router = APIRouter()


@router.get("/", response_class=HTMLResponse)
def home(
    request: Request,
    scenario: str | None = None,
    session: Session = Depends(get_db_session),
) -> HTMLResponse:
    """ホーム画面。既定は DB の実データ。?scenario= 指定時だけダミー表示
    （デザイン検証用。一覧は samples/scenarios.py）。"""
    rotation_cards: tuple[RotationCardView, ...] = ()
    if scenario is None:
        snapshot = build_portfolio_snapshot(session)
        # ダミー表示に実データの記録を混ぜない（CLAUDE.md）
        try:
            changes = list_rule_changes(session, limit=HOME_RULE_CHANGE_LIMIT)
        except SQLAlchemyError:
            # 記録だけが読めない典型は、マイグレーション未適用で
            # テーブルが無いとき。そのために資産額まで隠さない
            changes = None
        try:
            rotation_cards = _rotation_cards(session)
        except SQLAlchemyError:
            # 判定履歴の表が無い（マイグレーション未適用）ときも資産額は出す
            session.rollback()
            rotation_cards = ()
    else:
        try:
            snapshot = get_scenario(scenario)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="そのシナリオはありません") from exc
        changes = ()

    return templates.TemplateResponse(
        request=request,
        name="home.html",
        context={
            "view": build_home(
                snapshot,
                current_path="/",
                rule_changes=changes,
                rotation_cards=rotation_cards,
            ),
            "scenario": scenario,
        },
    )


def _rotation_cards(session: Session) -> tuple[RotationCardView, ...]:
    """乗換戦略の保有ごとの ROTATION カード（設計 6章・9-8）。判定履歴を読むだけで書かない（G4）。"""
    return tuple(
        build_rotation_card(
            instrument,
            latest_snapshot(session, instrument.id),
            held_since=held_since(session, instrument.id),
        )
        for instrument in list_instruments(session)
        if instrument.classification is Classification.SATELLITE
        and instrument.strategy is SatelliteStrategy.ROTATION
        and instrument.status is InstrumentStatus.HOLDING
    )
