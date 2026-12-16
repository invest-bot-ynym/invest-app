"""保有一覧（`/holdings`）・銘柄詳細（`/holdings/{ticker}`）・次回決算日の入力。"""

import json
from datetime import UTC, date, datetime
from fractions import Fraction

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from src.charts.period import ChartPeriod, parse_period
from src.domain.types import (
    Classification,
    InstrumentStatus,
    SatelliteStrategy,
    SecurityKind,
)
from src.market.chart_series import price_series_for_snapshot
from src.market.financial_trends import load_financial_trends
from src.market.rotation_run import held_since
from src.routes.common import _instrument_by_ticker, templates
from src.samples.scenarios import DEFAULT_SCENARIO, get_holdings_scenario, get_scenario
from src.storage.ai_opinions_source import load_ai_opinions
from src.storage.deps import get_db_session
from src.storage.earnings_dates_repo import add_earnings_date, latest_earnings_date
from src.storage.instruments_repo import StoredInstrument
from src.storage.models import RotationSnapshot
from src.storage.portfolio import build_portfolio_snapshot
from src.storage.rotation_snapshots_repo import latest_snapshot, previous_snapshot
from src.storage.screening_scores_repo import list_published_scores, score_history
from src.storage.securities_repo import cik_for_symbol
from src.view.data_status import quarantine_notice
from src.view.financial_trends import FinancialTrendsView, build_financial_trends
from src.view.holding_general import build_general_detail
from src.view.holdings import build_holdings
from src.view.home import build_home
from src.view.rotation_charts import RotationChartsView, build_rotation_charts
from src.view.rotation_detail import build_rotation_detail

router = APIRouter()


def _rotation_holding_instrument(
    session: Session, ticker: str
) -> StoredInstrument | None:
    """区分 SATELLITE・戦略 ROTATION・状態 HOLDING の銘柄だけ返す（それ以外・未登録は None）。

    `/holdings/{ticker}` の GET・POST（決算日入力）で対象を揃えるための共通判定。
    """
    instrument = _instrument_by_ticker(session, ticker)
    if (
        instrument is not None
        and instrument.classification is Classification.SATELLITE
        and instrument.strategy is SatelliteStrategy.ROTATION
        and instrument.status is InstrumentStatus.HOLDING
    ):
        return instrument
    return None


def _quarantine_text(session: Session, instrument: StoredInstrument) -> str | None:
    """その銘柄の最新の決算が検疫中のときの知らせ（ブラウザの中で、公開データがあるときだけ。P3 Task 10）。"""
    if instrument.kind is SecurityKind.ETF:
        return None
    try:
        return quarantine_notice(cik_for_symbol(session, instrument.ticker))
    except SQLAlchemyError:
        session.rollback()
        return None


def _financial_trends_view(
    session: Session, instrument: StoredInstrument
) -> FinancialTrendsView:
    """業績推移の表示モデル（計画 Task 5）。ETF には出さない（Global Constraints）。

    `as_of` は表示した時点（両画面で同じ規則。設計 5章）。cik が引けない・財務
    データが無いときも build_financial_trends が「? データ不足」を返す。
    """
    if instrument.kind is SecurityKind.ETF:
        return build_financial_trends(None, is_etf=True)
    cik = cik_for_symbol(session, instrument.ticker)
    if cik is None:
        return build_financial_trends(None, is_etf=False)
    trends = load_financial_trends(
        session, cik=cik, as_of=datetime.now(UTC).replace(tzinfo=None)
    )
    return build_financial_trends(trends, is_etf=False)


def _rotation_valuation_score(session: Session, ticker: str) -> int | None:
    """公開中の ROTATION スコアの Valuation（設計 R5「自動で出せるもの…Valuation」）。

    公開 run が無い・対象銘柄の行が無い・Valuation が未算出なら None
    （画面側は「?」のまま。欠損を「問題なし」と読ませない）。
    """
    for row in list_published_scores(session, score_kind=SatelliteStrategy.ROTATION.value):
        if row.symbol == ticker:
            return row.axis_scores.get("valuation")
    return None


def _rotation_charts(
    session: Session,
    instrument: StoredInstrument,
    snapshot: RotationSnapshot,
    period: ChartPeriod,
) -> RotationChartsView:
    """判定の根拠節に出すチャート一式（計画 Task 5）。`snapshot` は必須（None のときは呼ばない）。

    価格は表示中の判定が使った価格 run（H2）。起点日は判定の evidence から読む
    （ISO 文字列として読めなければ None。チャートの組み立てで出た例外は握りつぶさない）。
    """
    bars = price_series_for_snapshot(
        session,
        symbol=snapshot.symbol,
        evaluation_date=snapshot.evaluation_date,
    )
    history = score_history(
        session, symbol=instrument.ticker, score_kind=SatelliteStrategy.ROTATION.value
    )
    evidence_raw = json.loads(snapshot.evidence)
    evidence: dict[str, object] = evidence_raw if isinstance(evidence_raw, dict) else {}
    start_raw = evidence.get("start_date")
    start_date: date | None = None
    if isinstance(start_raw, str):
        try:
            start_date = date.fromisoformat(start_raw)
        except ValueError:
            start_date = None
    stop_price = (
        Fraction(snapshot.stop_price_micros, 1_000_000)
        if snapshot.stop_price_micros is not None
        else None
    )
    return build_rotation_charts(
        ticker=instrument.ticker,
        period=period,
        bars=bars,
        stop_price=stop_price,
        start_date=start_date,
        earnings_date=snapshot.earnings_date,
        history=history,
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
    period: str | None = None,
    session: Session = Depends(get_db_session),
) -> HTMLResponse:
    """乗換戦略の保有は Rotation 詳細（設計 6章・9-8）。判定履歴を読むだけで書かない（G4）。

    それ以外の保有（CORE・育成戦略）は汎用の銘柄詳細（計画 Task 5・K6）。候補・未登録は
    行き止まりを作らないために従来どおり遷移先だけ用意する。`period` は根拠節のチャートの
    期間（不正・省略は既定へ。H4）。
    """
    try:
        instrument = _rotation_holding_instrument(session, ticker)
        if instrument is not None:
            latest = latest_snapshot(session, instrument.id)
            previous = (
                previous_snapshot(session, instrument.id, before=latest.evaluation_date)
                if latest is not None
                else None
            )
            charts = (
                _rotation_charts(session, instrument, latest, parse_period(period))
                if latest is not None
                else None
            )
            # 未判定（latest が無い）ときは根拠節ごと出ないので渡さない（K7）
            financial_trends = (
                _financial_trends_view(session, instrument) if latest is not None else None
            )
            return templates.TemplateResponse(
                request=request,
                name="holding_rotation.html",
                context={
                    "view": build_rotation_detail(
                        instrument,
                        latest,
                        previous,
                        earnings_input=latest_earnings_date(session, instrument.id),
                        valuation_score=_rotation_valuation_score(session, ticker),
                        charts=charts,
                        financial_trends=financial_trends,
                        ai_opinions=load_ai_opinions(
                            session, instrument_id=instrument.id, ticker=instrument.ticker
                        ),
                        held_since=held_since(session, instrument.id),
                    ),
                    "quarantine_text": _quarantine_text(session, instrument),
                },
            )
        general_instrument = _instrument_by_ticker(session, ticker)
        if (
            general_instrument is not None
            and general_instrument.status is InstrumentStatus.HOLDING
        ):
            return templates.TemplateResponse(
                request=request,
                name="holding_general.html",
                context={
                    "view": build_general_detail(
                        general_instrument,
                        _financial_trends_view(session, general_instrument),
                        current_path="/holdings",
                        ai_opinions=load_ai_opinions(
                            session,
                            instrument_id=general_instrument.id,
                            ticker=general_instrument.ticker,
                        ),
                    ),
                    "quarantine_text": _quarantine_text(session, general_instrument),
                },
            )
    except SQLAlchemyError:
        # 判定履歴の表が無い（マイグレーション未適用）ときは従来の行き止まりへ倒す
        session.rollback()
    snapshot = get_scenario(DEFAULT_SCENARIO)
    return templates.TemplateResponse(
        request=request,
        name="not_ready.html",
        context={
            "view": build_home(snapshot, current_path="/holdings"),
            "label": ticker,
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
    instrument = _rotation_holding_instrument(session, ticker)
    if instrument is None:
        raise HTTPException(status_code=404, detail="対象の銘柄がありません")

    form = await request.form()
    raw = str(form.get("earnings_date", "")).strip()
    try:
        earnings_date = date.fromisoformat(raw)
    except ValueError:
        latest = latest_snapshot(session, instrument.id)
        previous = (
            previous_snapshot(session, instrument.id, before=latest.evaluation_date)
            if latest is not None
            else None
        )
        # チャートは既定期間で出す（H6。400 再描画に ?period= は無い）
        charts = (
            _rotation_charts(session, instrument, latest, parse_period(None))
            if latest is not None
            else None
        )
        # GET と同じく、判定があるときだけ業績推移を渡す（K7）
        financial_trends = (
            _financial_trends_view(session, instrument) if latest is not None else None
        )
        return templates.TemplateResponse(
            request=request,
            name="holding_rotation.html",
            context={
                "view": build_rotation_detail(
                    instrument,
                    latest,
                    previous,
                    earnings_input=latest_earnings_date(session, instrument.id),
                    earnings_error="日付として読み取れませんでした（例: 2026-09-24）",
                    valuation_score=_rotation_valuation_score(session, ticker),
                    charts=charts,
                    financial_trends=financial_trends,
                    held_since=held_since(session, instrument.id),
                ),
                "quarantine_text": _quarantine_text(session, instrument),
            },
            status_code=400,
        )

    add_earnings_date(session, instrument.id, earnings_date)
    return RedirectResponse(url=f"/holdings/{ticker}", status_code=303)
