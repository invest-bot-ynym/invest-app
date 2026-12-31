"""保有一覧（`/holdings`）と銘柄詳細（`/holdings/{ticker}`。持っていない銘柄を含む）。"""

from dataclasses import replace
from datetime import UTC, date, datetime
from fractions import Fraction

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from src.ai.facts import is_etf
from src.analysis.candidates import CandidateState
from src.analysis.segments import Segment
from src.charts.period import parse_period
from src.domain.gauge import holding_gauge, over_since
from src.domain.types import Holding, InstrumentStatus, SecurityKind, Settings
from src.market.candidate_list import load_candidate
from src.market.chart_series import price_series_through
from src.market.financial_trends import load_company_years
from src.market.holding_materials import (
    load_company_report,
    load_holding_materials,
    load_public_materials,
)
from src.market.thesis_inputs import numbers_of
from src.market.us_market_calendar import expected_bar_date
from src.market.us_market_time import to_new_york
from src.market.valuation_run import held_valuation
from src.routes.common import _instrument_by_ticker, templates
from src.samples.scenarios import get_holdings_scenario
from src.storage import signals_repo, theses_repo
from src.storage.ai_readings_source import load_ai_readings
from src.storage.analysis_repo import answered_holdings
from src.storage.ask_scenes import asked_events
from src.storage.deps import get_db_session
from src.storage.earnings_dates_repo import latest_earnings_date
from src.storage.input_facts import asks_earnings
from src.storage.instruments_repo import StoredInstrument, list_instruments
from src.storage.judged_rows import load_judged_rows
from src.storage.portfolio import build_portfolio_snapshot
from src.storage.securities_repo import cik_for_symbol
from src.storage.settings_repo import load_settings
from src.view.candidate_detail import build_candidate_detail
from src.view.data_status import current_data_status, quarantine_notice
from src.view.financial_trends import FinancialTrendsView, build_financial_trends
from src.view.holding_detail import DetailView, build_detail, build_detail_chart
from src.view.holdings import build_holdings
from src.view.nav import FrameView, Tab
from src.view.valuation import build_valuation

router = APIRouter()


def _is_rotation_holding(instrument: StoredInstrument) -> bool:
    """枠が rotation・状態 HOLDING か（持っていない銘柄の画面の、比べる相手）。"""
    return (
        instrument.segment is Segment.ROTATION
        and instrument.status is InstrumentStatus.HOLDING
    )


def _quarantine_text(session: Session, ticker: str, *, is_etf: bool) -> str | None:
    """その銘柄の最新の決算が検疫中のときの知らせ（ブラウザの中で、公開データがあるときだけ。P3 Task 10）。"""
    if is_etf:
        return None
    try:
        return quarantine_notice(cik_for_symbol(session, ticker))
    except SQLAlchemyError:
        session.rollback()
        return None


def _holding_quarantine_text(session: Session, instrument: StoredInstrument) -> str | None:
    return _quarantine_text(session, instrument.ticker, is_etf=instrument.kind is SecurityKind.ETF)


def _financial_trends_view(
    session: Session, ticker: str, *, is_etf: bool, is_core: bool, is_held: bool
) -> FinancialTrendsView:
    """業績推移の表示モデル（計画 Task 5）。ETF には出さない（Global Constraints）。

    `as_of` は表示した時点（両画面で同じ規則。設計 5章）。cik が引けない・財務
    データが無いときも build_financial_trends が「? データ不足」を返す。
    `is_core` は、core で持っているか、core の候補の条件がそろうか。値段の高さは core だけに出す
    （一式の会社は rotation の条件もそろうことがあるので、値の有無では決めない）。持っている銘柄は、
    一式に値があっても端末の株価で計算する（ほかの数字と株価の日がそろう。設計 31 章）。
    """
    from src.browser import market_entry

    if is_etf:
        return build_financial_trends(None, is_etf=True)
    cik = cik_for_symbol(session, ticker)
    if cik is None:
        return build_financial_trends(None, is_etf=False)
    now = datetime.now(UTC).replace(tzinfo=None)
    years = load_company_years(session, cik=cik, as_of=now)
    found = None
    if is_core and is_held:
        found = held_valuation(session, ticker, cik=cik, as_of=now)
    elif is_core:
        found = market_entry.current_valuation(ticker, cik)  # ブラウザの外（PC の開発用）では常に None
    valuation = build_valuation(found, is_held=is_held, today=today_new_york())
    return build_financial_trends(
        years.trends, is_etf=False, earning=years.earning, valuation=valuation
    )


def _sec_through() -> date | None:
    """公開データの取り込みの済んだ日（データの状態の画面と同じ出どころ）。分からなければ None。"""
    status = current_data_status()
    return None if status is None else status.sec_day


def _over_since(
    session: Session,
    instrument: StoredInstrument,
    holding: Holding,
    settings: Settings,
    row: signals_repo.StoredEvaluation | None,
) -> date | None:
    """高値を更新し続けている最初の日（その日に 1 回だけ、あふれる演出を流す）。更新中でなければ None。"""
    signals = holding.signals
    if row is None or signals is None or not holding_gauge(holding, settings).over:
        return None
    if signals.entry_value is None or not row.entry_value_micros:
        return None
    surge = (
        settings.rotation_surge_pct
        if instrument.segment is Segment.ROTATION
        else settings.multibagger_surge_pct
    )
    return over_since(
        signals_repo.price_days(session, instrument.id, instrument.run_no),
        factor=Fraction(signals.entry_value) * 1_000_000 / row.entry_value_micros,
        surge_pct=surge,
    )


def _detail_view(
    session: Session,
    instrument: StoredInstrument,
    *,
    period: str | None = None,
) -> DetailView:
    """銘柄詳細の表示モデル。"""
    now = datetime.now(UTC)
    snapshot = build_portfolio_snapshot(session, now=now)
    holding = next(h for h in snapshot.holdings if h.instrument_id == instrument.id)
    assert holding.signals is not None  # DB の snapshot の保有は必ず持つ
    expected_day = expected_bar_date(now)
    earnings_date = None
    if asks_earnings(instrument):
        earnings_date = latest_earnings_date(session, instrument.id)

    judged = load_judged_rows(session, instrument)
    row = judged.row
    bars = None
    if row is not None:
        bars = price_series_through(session, symbol=instrument.ticker, through=row.trade_date)
    thesis = None
    public_row = None
    if instrument.segment is Segment.MULTIBAGGER:
        thesis = theses_repo.current_thesis(
            session, instrument.id, theses_repo.thesis_position(instrument)
        )
    if thesis is not None:
        public_row = load_public_materials(session, instrument.ticker).row

    today = snapshot.today or expected_day
    return build_detail(
        instrument,
        holding,
        settings=snapshot.settings,
        expected_day=expected_day,
        today=today,
        over_since=_over_since(session, instrument, holding, snapshot.settings, row),
        earnings_date=earnings_date,
        row=row,
        previous=judged.previous,
        entry_micros=judged.entry_micros,
        previous_entry_micros=judged.previous_entry_micros,
        events=signals_repo.events_for(session, instrument.id),
        materials=load_holding_materials(session, instrument, holding.signals, now=now),
        charts=build_detail_chart(
            instrument,
            holding,
            row,
            bars,
            period=parse_period(period),
            earnings_date=earnings_date,
        ),
        trends=_financial_trends_view(
            session,
            instrument.ticker,
            is_etf=instrument.kind is SecurityKind.ETF,
            is_core=instrument.segment is Segment.CORE and not is_etf(session, instrument),
            is_held=True,
        ),
        ai_readings=load_ai_readings(session, instrument, is_etf=is_etf(session, instrument)),
        sec_through=_sec_through(),
        thesis=thesis,
        thesis_now=None if public_row is None else numbers_of(public_row),
        thesis_period_end=None if public_row is None else public_row.basis_period_end,
        # 同じ画面の「AI 解説」に出すのは最新の 1 つだけなので、その本文に載っている合図だけを読みへつなぐ
        asked_event_ids=asked_events(
            answered_holdings(
                session, instrument_id=instrument.id, position_no=instrument.position_no
            )[:1],
            holding.signals.open_events,
        ),
    )


def today_new_york() -> date:
    """米国東部の今日（候補の決算日と、見送った日の基準）。"""
    return to_new_york(datetime.now(UTC).replace(tzinfo=None)).date()


def candidate_page(
    request: Request,
    session: Session,
    ticker: str,
    *,
    error: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    """持っていない銘柄の画面。銘柄の一覧にも登録にも無ければ 404 の画面。"""
    settings = load_settings(session)
    risk_days = settings.earnings_risk_days
    found = load_candidate(session, ticker, today=today_new_york(), risk_days=risk_days)
    if found is None:
        return templates.TemplateResponse(
            request=request,
            name="not_found.html",
            context={
                "view": {
                    "frame": FrameView(Tab.PICKS, "お知らせ", back_href="/"),
                    "message": "その銘柄はありません",
                    "link": ("/screening", "候補の画面へ"),
                }
            },
            status_code=404,
        )
    instrument = _instrument_by_ticker(session, ticker)
    ai_readings = None
    if instrument is not None and not found.is_etf:
        # 頼む入口は、主役のすぐ下の板だけにする
        ai_readings = replace(
            load_ai_readings(session, instrument, is_etf=False), prompt_href=None
        )
    view = build_candidate_detail(
        found,
        risk_days=risk_days,
        stop_pct=settings.rotation_stop_pct,
        instrument=instrument,
        report=load_company_report(session, cik=found.cik, is_etf=found.is_etf),
        trends=_financial_trends_view(
            session,
            ticker,
            is_etf=found.is_etf,
            is_core=any(
                s.segment is Segment.CORE and s.state is CandidateState.QUALIFIED
                for s in found.segments
            ),
            is_held=False,
        ),
        sec_through=_sec_through(),
        ai_readings=ai_readings,
        held_rotation=[
            held.ticker
            for held in list_instruments(session)
            if _is_rotation_holding(held) and not is_etf(session, held)
        ],
        error=error,
    )
    return templates.TemplateResponse(
        request=request,
        name="candidate_detail.html",
        context={
            "view": view,
            "quarantine_text": _quarantine_text(session, ticker, is_etf=found.is_etf),
        },
        status_code=status_code,
    )


@router.get("/holdings", response_class=HTMLResponse)
def holdings(
    request: Request,
    scenario: str | None = None,
    session: Session = Depends(get_db_session),
) -> HTMLResponse:
    """銘柄の一覧。既定は DB の実データ。?scenario= 指定時だけダミー表示。

    未知のシナリオは 404（開発用の切替なので黙って既定へ落とさない）。
    """
    if scenario is None:
        snapshot = build_portfolio_snapshot(session)
    else:
        try:
            snapshot = get_holdings_scenario(scenario)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="そのシナリオはありません") from exc

    return templates.TemplateResponse(
        request=request,
        name="holdings.html",
        context={"view": build_holdings(snapshot)},
    )


@router.get("/holdings/{ticker}", response_class=HTMLResponse)
def holding_detail(
    request: Request,
    ticker: str,
    session: Session = Depends(get_db_session),
) -> HTMLResponse:
    """銘柄の詳細。保有は保有の画面、ほかは持っていない銘柄の画面。"""
    ticker = ticker.upper()
    instrument = _instrument_by_ticker(session, ticker)
    if instrument is None or instrument.status is not InstrumentStatus.HOLDING:
        return candidate_page(request, session, ticker)
    return templates.TemplateResponse(
        request=request,
        name="holding_detail.html",
        context={
            "view": _detail_view(session, instrument, period=request.query_params.get("period")),
            "quarantine_text": _holding_quarantine_text(session, instrument),
        },
    )
