"""保有一覧（`/holdings`）・銘柄詳細（`/holdings/{ticker}`。持っていない銘柄を含む）・次回決算日の入力。"""

from datetime import UTC, date, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from src.ai.facts import is_etf
from src.analysis.segments import Segment
from src.charts.period import parse_period
from src.domain.types import InstrumentStatus, SecurityKind
from src.market.candidate_list import load_candidate
from src.market.chart_series import price_series_through
from src.market.financial_trends import load_financial_trends
from src.market.holding_materials import (
    load_company_report,
    load_holding_materials,
    load_public_materials,
)
from src.market.thesis_inputs import numbers_of
from src.market.us_market_calendar import expected_bar_date
from src.market.us_market_time import to_new_york
from src.routes.common import _instrument_by_ticker, templates
from src.samples.scenarios import get_holdings_scenario
from src.storage import positions_repo, signals_repo, theses_repo
from src.storage.ai_readings_source import load_ai_readings
from src.storage.analysis_repo import answered_holdings
from src.storage.ask_scenes import asked_events
from src.storage.deps import get_db_session
from src.storage.earnings_dates_repo import add_earnings_date, latest_earnings_date
from src.storage.instruments_repo import StoredInstrument, list_instruments
from src.storage.portfolio import build_portfolio_snapshot
from src.storage.securities_repo import cik_for_symbol
from src.storage.settings_repo import load_settings
from src.view.candidate_detail import build_candidate_detail
from src.view.data_status import current_data_status, quarantine_notice
from src.view.earnings_form import build_earnings_form
from src.view.financial_trends import FinancialTrendsView, build_financial_trends
from src.view.holding_detail import DetailView, build_detail, build_detail_chart
from src.view.holdings import build_holdings
from src.view.nav import build_nav

router = APIRouter()


def _is_rotation_holding(instrument: StoredInstrument) -> bool:
    """枠が rotation・状態 HOLDING か（決算日の入力の対象）。"""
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


def _financial_trends_view(session: Session, ticker: str, *, is_etf: bool) -> FinancialTrendsView:
    """業績推移の表示モデル（計画 Task 5）。ETF には出さない（Global Constraints）。

    `as_of` は表示した時点（両画面で同じ規則。設計 5章）。cik が引けない・財務
    データが無いときも build_financial_trends が「? データ不足」を返す。
    """
    if is_etf:
        return build_financial_trends(None, is_etf=True)
    cik = cik_for_symbol(session, ticker)
    if cik is None:
        return build_financial_trends(None, is_etf=False)
    trends = load_financial_trends(
        session, cik=cik, as_of=datetime.now(UTC).replace(tzinfo=None)
    )
    return build_financial_trends(trends, is_etf=False)


def _sec_through() -> date | None:
    """公開データの取り込みの済んだ日（データの状態の画面と同じ出どころ）。分からなければ None。"""
    status = current_data_status()
    if status is None:
        return None
    try:
        return date.fromisoformat(status.sec_date_text)
    except ValueError:
        return None


def _detail_view(
    session: Session,
    instrument: StoredInstrument,
    *,
    period: str | None = None,
    earnings_error: str | None = None,
) -> DetailView:
    """銘柄詳細の表示モデル。決算日の入力は乗換戦略の保有だけ。"""
    now = datetime.now(UTC)
    snapshot = build_portfolio_snapshot(session, now=now)
    holding = next(h for h in snapshot.holdings if h.instrument_id == instrument.id)
    assert holding.signals is not None  # DB の snapshot の保有は必ず持つ
    expected_day = expected_bar_date(now)

    earnings_date = None
    earnings_form = None
    if _is_rotation_holding(instrument):
        earnings_date = latest_earnings_date(session, instrument.id)
        earnings_form = build_earnings_form(
            instrument.ticker,
            saved=earnings_date,
            as_of=expected_day,
            error=earnings_error,
        )

    row = signals_repo.latest_evaluation(session, instrument.id, instrument.run_no)
    previous = None
    if row is not None:
        previous = signals_repo.evaluation_on_or_before(
            session, instrument.id, instrument.run_no, row.trade_date - timedelta(days=1)
        )
    bars = None
    if row is not None:
        bars = price_series_through(session, symbol=instrument.ticker, through=row.trade_date)
    thesis = None
    public_row = None
    if instrument.segment is not Segment.CORE:
        thesis = theses_repo.current_thesis(
            session, instrument.id, theses_repo.thesis_position(instrument)
        )
    has_candidate_thesis = (
        thesis is None
        and instrument.segment is Segment.ROTATION
        and theses_repo.current_thesis(session, instrument.id, 0) is not None
    )
    if thesis is not None and instrument.segment is Segment.MULTIBAGGER:
        public_row = load_public_materials(session, instrument.ticker).row

    change = positions_repo.latest_segment_change(
        session, instrument.ticker, instrument.position_no
    )
    undo_on = None
    if change is not None and change.to_segment == instrument.segment.value:
        undo_on = change.changed_on

    return build_detail(
        instrument,
        holding,
        settings=snapshot.settings,
        expected_day=expected_day,
        current_path="/holdings",
        row=row,
        previous=previous,
        entry_micros=None
        if row is None
        else positions_repo.entry_value_on(session, instrument, row),
        previous_entry_micros=None
        if previous is None
        else positions_repo.entry_value_on(session, instrument, previous),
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
            session, instrument.ticker, is_etf=instrument.kind is SecurityKind.ETF
        ),
        ai_readings=load_ai_readings(session, instrument, is_etf=is_etf(session, instrument)),
        earnings_form=earnings_form,
        undo_changed_on=undo_on,
        sec_through=_sec_through(),
        thesis=thesis,
        thesis_now=None if public_row is None else numbers_of(public_row),
        thesis_period_end=None if public_row is None else public_row.basis_period_end,
        has_candidate_thesis=has_candidate_thesis,
        # 同じ画面の「AI の読み」に出すのは最新の 1 つだけなので、その本文に載っている合図だけを読みへつなぐ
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
    risk_days = load_settings(session).earnings_risk_days
    found = load_candidate(session, ticker, today=today_new_york(), risk_days=risk_days)
    if found is None:
        return templates.TemplateResponse(
            request=request,
            name="not_found.html",
            context={
                "view": {
                    "nav": build_nav("/screening"),
                    "message": "その銘柄はありません",
                    "link": ("/screening", "候補の画面へ"),
                }
            },
            status_code=404,
        )
    instrument = _instrument_by_ticker(session, ticker)
    ai_readings = None
    if instrument is not None and not found.is_etf:
        ai_readings = load_ai_readings(session, instrument, is_etf=False)
    view = build_candidate_detail(
        found,
        risk_days=risk_days,
        instrument=instrument,
        report=load_company_report(session, cik=found.cik, is_etf=found.is_etf),
        trends=_financial_trends_view(session, ticker, is_etf=found.is_etf),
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
    """保有・候補一覧。既定は DB の実データ。?scenario= 指定時だけダミー表示。

    未知のシナリオは 404（開発用の切替なので黙って既定へ落とさない）。
    不正な並べ替えは既定へ戻す（ユーザーが触るURLなので、打ち間違いで
    画面が消えるのは困る）。判断は build_holdings に集めてある。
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
        context={
            "view": build_holdings(
                snapshot,
                query=dict(request.query_params),
                current_path="/holdings",
            )
        },
    )


@router.get("/holdings/{ticker}", response_class=HTMLResponse)
def holding_detail(
    request: Request,
    ticker: str,
    session: Session = Depends(get_db_session),
) -> HTMLResponse:
    """銘柄の詳細。保有は保有の画面（乗換戦略には決算日の入力）、ほかは持っていない銘柄の画面。"""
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


@router.post("/holdings/{ticker}/earnings")
async def holding_earnings_save(
    request: Request,
    ticker: str,
    session: Session = Depends(get_db_session),
) -> Response:
    """次回決算日の手入力（設計 9-6章）。更新・削除はしない追記のみ（earnings_dates_repo）。

    対象は乗換戦略の保有だけ（それ以外・未登録は 404）。日付として読めなければ
    保存せず、詳細画面をエラー表示つきで再描画する（/settings/rules/edit と同じ型。
    ステータスは 400）。読めれば追記して 303 で詳細画面へ戻す（PRG）。
    """
    instrument = _instrument_by_ticker(session, ticker)
    if instrument is None or not _is_rotation_holding(instrument):
        raise HTTPException(status_code=404, detail="対象の銘柄がありません")

    form = await request.form()
    raw = str(form.get("earnings_date", "")).strip()
    try:
        earnings_date = date.fromisoformat(raw)
    except ValueError:
        return templates.TemplateResponse(
            request=request,
            name="holding_detail.html",
            context={
                "view": _detail_view(
                    session,
                    instrument,
                    earnings_error="日付として読み取れませんでした（例: 2026-09-24）",
                ),
                "quarantine_text": _holding_quarantine_text(session, instrument),
            },
            status_code=400,
        )

    add_earnings_date(session, instrument.id, earnings_date)
    return RedirectResponse(url=f"/holdings/{ticker}", status_code=303)
