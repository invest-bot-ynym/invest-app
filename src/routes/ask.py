"""「AI 解説」の入口（`/ask`）。GET だけで、DB には書かない。"""

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from src.ai.facts import is_etf
from src.analysis.segments import Segment
from src.domain.types import Holding
from src.market.candidate_list import CandidateList, load_candidates
from src.market.us_market_time import to_new_york
from src.routes.common import _data_id, templates
from src.storage.analysis_repo import answered_holdings
from src.storage.ask_scenes import load_ask_scenes
from src.storage.deps import get_db_session
from src.storage.instruments_repo import list_instruments
from src.storage.models import CompanyMaterials
from src.storage.portfolio import build_portfolio_snapshot
from src.storage.securities_repo import cik_for_symbol
from src.storage.settings_repo import load_settings
from src.storage.theses_repo import current_thesis, thesis_position
from src.view.ask_page import AskStock, build_ask_page
from src.view.prompt_page import today_jst

router = APIRouter()


def _stocks(session: Session, holdings: tuple[Holding, ...]) -> tuple[list[AskStock], bool]:
    """（保有している個別株, ETF を持っているか）。"""
    thesis_enabled = load_settings(session).thesis_signals_enabled
    stored = {instrument.id: instrument for instrument in list_instruments(session)}
    stocks = []
    has_etf = False
    for holding in sorted(holdings, key=lambda h: h.ticker):
        instrument = None if holding.instrument_id is None else stored.get(holding.instrument_id)
        if instrument is None:
            continue
        if is_etf(session, instrument):
            has_etf = True
            continue
        cik = cik_for_symbol(session, holding.ticker)
        materials = None if cik is None else session.get(CompanyMaterials, cik)
        stocks.append(
            AskStock(
                ticker=holding.ticker,
                name=instrument.name,
                period_end=None if materials is None else materials.basis_period_end,
                answered=tuple(
                    answered_holdings(
                        session, instrument_id=instrument.id, position_no=instrument.position_no
                    )
                ),
                needs_thesis=thesis_enabled
                and instrument.segment is Segment.MULTIBAGGER
                and current_thesis(session, instrument.id, thesis_position(instrument)) is None,
            )
        )
    return stocks, has_etf


def _candidates(session: Session) -> list[CandidateList]:
    """3 つの枠の候補。候補の画面と同じ決まりと件数で選ぶ。"""
    settings = load_settings(session)
    return [
        load_candidates(
            session,
            segment,
            limit=settings.candidate_count,
            today=to_new_york(datetime.now(UTC).replace(tzinfo=None)).date(),
            risk_days=settings.earnings_risk_days,
            data_id=_data_id(),
        )
        for segment in Segment
    ]


@router.get("/ask", response_class=HTMLResponse)
def ask(request: Request, session: Session = Depends(get_db_session)) -> HTMLResponse:
    from src.browser import market_entry

    snapshot = build_portfolio_snapshot(session)
    try:
        stocks, has_etf = _stocks(session, snapshot.holdings)
        view = build_ask_page(
            stocks,
            load_ask_scenes(session, snapshot.holdings),
            today=today_jst(),
            candidates=_candidates(session),
            market=market_entry.current_market(),  # ブラウザの外（PC の開発用）では常に None
            has_etf=has_etf,
        )
    except SQLAlchemyError:
        session.rollback()  # AI の記録が読めなくても、画面は出す
        view = build_ask_page((), (), today=today_jst(), failed=True)
    return templates.TemplateResponse(request=request, name="ask.html", context={"view": view})
