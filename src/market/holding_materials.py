"""銘柄の詳細と AI に渡す事実が使う材料の読み出し（作り直し② B 部 Task 11。DB には書かない）。

株価の材料は、最新の判定の行の取引日までの足で出す（合図と同じ日の値にそろえる）。
会社の材料は、公開データの `company_materials` の行を読むだけで、ここでは作り直さない。
値は Fraction。分からないものは None。
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from fractions import Fraction

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.analysis.price_materials import (
    distance_from_high,
    excess_return,
    overextension,
    recent_surge,
    rise_from_low,
    to_eval_basis,
)
from src.analysis.signals import SignalKind, SignalState
from src.browser.runtime import is_browser
from src.domain.signal_board import HoldingSignals
from src.domain.types import SecurityKind
from src.market.sec_daily.filings_8k import KEEP_DAYS
from src.market.signal_inputs import (
    BENCHMARK_SYMBOL,
    PriceRun,
    SeriesBars,
    load_bars,
    load_run,
    nearest_on_or_before,
)
from src.storage import signals_repo
from src.storage.instruments_repo import StoredInstrument
from src.storage.models import CompanyMaterials, Sec8kFiling, Security
from src.storage.securities_repo import cik_for_symbol

_MICROS = 1_000_000


@dataclass(frozen=True)
class Filing:
    """8-K の 1 件。`items` は「,」区切りの番号（None は分からない）。"""

    filed: date
    accn: str
    items: str | None


@dataclass(frozen=True)
class PriceValues:
    distance_from_high: Fraction | None = None
    excess_return: Fraction | None = None
    above_average: Fraction | None = None  # 終値 ÷ 50 日移動平均 − 1
    month_return: Fraction | None = None  # 直近 21 取引日の上昇率
    week_return: Fraction | None = None  # 直近 5 取引日の上昇率
    month_peak: Fraction | None = None  # 過去半年の、21 取引日の上昇率の最大
    week_peak: Fraction | None = None  # 過去半年の、5 取引日の上昇率の最大
    rise_from_low: Fraction | None = None  # 終値 ÷ 直近 252 取引日の終値の最小 − 1


@dataclass(frozen=True)
class CompanyValues:
    basis_period_end: date | None = None
    basis_accepted: datetime | None = None
    revenue_growth: Fraction | None = None
    gross_profit_growth: Fraction | None = None
    gross_profit_to_assets: Fraction | None = None
    gross_margin: Fraction | None = None
    share_change: Fraction | None = None
    asset_profit_gap: Fraction | None = None
    payout_ratio: Fraction | None = None
    fcf_coverage: Fraction | None = None
    dividend_streak_years: int | None = None
    is_loss: bool | None = None
    operating_cf_falling: bool | None = None
    debt_rising: bool | None = None
    dividend_yield: Fraction | None = None


@dataclass(frozen=True)
class Drawdown:
    """急落の合図が出ているときに並べるもの（設計 6-1）。"""

    high_date: date
    trade_date: date
    spy_change: Fraction | None
    filings: tuple[Filing, ...]  # 高値の日より後の 8-K（新しい順）
    filings_from: date | None  # `filings_8k_from`
    cik: int | None


@dataclass(frozen=True)
class HoldingMaterials:
    is_etf: bool
    price: PriceValues
    company: CompanyValues
    drawdown: Drawdown | None = None


def filings_covered_from(filings_from: date | None, sec_through: date | None) -> date | None:
    """8-K の一覧がそろっている初日。古い行は保存の期限で消えるので、その日より前は数えない。"""
    if filings_from is None or sec_through is None:
        return None
    return max(filings_from, sec_through - timedelta(days=KEEP_DAYS))


def is_filings_unread(cik: int) -> bool:
    """ブラウザが、この会社の 8-K の一覧をまだ読めていない（通信が切れているとき）。"""
    if not is_browser():
        return False
    from src.browser.market_entry import is_facts_missing

    return is_facts_missing(cik)


def filings_start(row: CompanyMaterials | None) -> date | None:
    """8-K の一覧がそろっている初日。ブラウザが一覧をまだ読めていない会社は、分からない（None）。

    日付は公開データの本体に、一覧は会社ごとに後から読む分割に入っている。日付だけを見ると、
    通信が切れているだけの会社に「8-K はありません」と書いてしまう。
    """
    if row is None or is_filings_unread(row.cik):
        return None
    return row.filings_8k_from


def _ratio(text: str | None) -> Fraction | None:
    return None if text is None else Fraction(text)


def _price_values(
    session: Session, run: PriceRun | None, bars: SeriesBars | None, day: date | None
) -> PriceValues:
    if run is None or bars is None or day is None or day not in bars.splits:
        return PriceValues()
    closes = [(d, bars.splits[d]) for d in bars.days if d <= day]
    spy_id = run.security_ids[BENCHMARK_SYMBOL]
    spy = load_bars(session, run.run_id, spy_id)
    over, surge = overextension(closes), recent_surge(closes)
    return PriceValues(
        distance_from_high=distance_from_high(closes),
        excess_return=excess_return(closes, [(d, spy.splits[d]) for d in spy.days if d <= day]),
        above_average=None if over is None else over[0],
        month_return=None if over is None else over[1],
        week_return=None if over is None else over[2],
        month_peak=None if surge is None else surge[0],
        week_peak=None if surge is None else surge[1],
        rise_from_low=rise_from_low(closes),
    )


def dividend_yield_on(
    row: CompanyMaterials, bars: SeriesBars | None, day: date | None, close: Fraction | None
) -> Fraction | None:
    """1 年分の配当を、決算期末の株数の基準から判定の日の基準に直して、行の終値で割る。"""
    dps = _ratio(row.dps_ttm)
    if dps is None or bars is None or day is None or close is None or close <= 0:
        return None
    if row.basis_period_end is None or day not in bars.ratios:
        return None
    basis = nearest_on_or_before(row.basis_period_end, bars.ratios)
    if basis is None:
        return None
    converted = to_eval_basis(dps, ratio_at_value=bars.ratios[basis], ratio_at_eval=bars.ratios[day])
    return converted / close


def _company_values(
    row: CompanyMaterials | None, bars: SeriesBars | None, day: date | None, close: Fraction | None
) -> CompanyValues:
    if row is None:
        return CompanyValues()
    return CompanyValues(
        basis_period_end=row.basis_period_end,
        basis_accepted=row.basis_accepted,
        revenue_growth=_ratio(row.revenue_growth),
        gross_profit_growth=_ratio(row.gross_profit_growth),
        gross_profit_to_assets=_ratio(row.gross_profit_to_assets),
        gross_margin=_ratio(row.gross_margin),
        share_change=_ratio(row.share_change),
        asset_profit_gap=_ratio(row.asset_profit_gap),
        payout_ratio=_ratio(row.payout_ratio),
        fcf_coverage=_ratio(row.fcf_coverage),
        dividend_streak_years=row.dividend_streak_years,
        is_loss=row.is_loss,
        operating_cf_falling=row.operating_cf_falling,
        debt_rising=row.debt_rising,
        dividend_yield=dividend_yield_on(row, bars, day, close),
    )


def load_filings(session: Session, cik: int, *, after: date | None) -> tuple[Filing, ...]:
    """8-K の一覧（新しい順）。`after` があれば、その日より後だけ。"""
    query = select(Sec8kFiling).where(Sec8kFiling.cik == cik)
    if after is not None:
        query = query.where(Sec8kFiling.filed > after)
    rows = session.scalars(query.order_by(Sec8kFiling.filed.desc(), Sec8kFiling.accn.desc()))
    return tuple(Filing(f.filed, f.accn, f.items) for f in rows)


@dataclass(frozen=True)
class CompanyReport:
    """株価を使わない会社の材料と、材料の基準の期末より後の 8-K（持っていない銘柄の画面）。"""

    materials: HoldingMaterials
    filings: tuple[Filing, ...]
    filings_from: date | None
    cik: int | None


def load_company_report(session: Session, *, cik: int | None, is_etf: bool) -> CompanyReport:
    row = None if cik is None or is_etf else session.get(CompanyMaterials, cik)
    company = _company_values(row, None, None, None)
    filings: tuple[Filing, ...] = ()
    if cik is not None and not is_etf:
        filings = load_filings(session, cik, after=company.basis_period_end)
    return CompanyReport(
        materials=HoldingMaterials(is_etf=is_etf, price=PriceValues(), company=company),
        filings=filings,
        filings_from=filings_start(row),
        cik=cik,
    )


# 高値を探す取引日の数（`distance_from_high` の既定と同じ）
_HIGH_WINDOW = 252


@dataclass(frozen=True)
class MarketDrop:
    """直近 252 取引日の終値の高値からの下げと、同じ期間の SPY の動き。買った日にも買値にも依らない。"""

    high_date: date
    drop: Fraction
    spy_change: Fraction | None


@dataclass(frozen=True)
class PublicMaterials:
    """公開の値だけの材料（AI へ渡す本文に使う）。判定の行を読まないので、買った日も買値も混ざらない。

    `day` は手元の株価のいちばん新しい取引日（株価が無ければ None）。
    """

    day: date | None
    price: PriceValues
    drop: MarketDrop | None
    company: CompanyValues
    row: CompanyMaterials | None
    cik: int | None


def _market_drop(session: Session, run: PriceRun, bars: SeriesBars, day: date) -> MarketDrop | None:
    closes = [(d, bars.splits[d]) for d in bars.days if d <= day]
    if len(closes) < _HIGH_WINDOW:
        return None
    high_date, high = max(closes[-_HIGH_WINDOW:], key=lambda bar: (bar[1], bar[0]))
    spy = load_bars(session, run.run_id, run.security_ids[BENCHMARK_SYMBOL])
    start, end = spy.splits.get(high_date), spy.splits.get(day)
    spy_change = None if start is None or end is None else end / start - 1
    return MarketDrop(high_date, bars.splits[day] / high - 1, spy_change)


def load_public_materials(session: Session, ticker: str) -> PublicMaterials:
    run = load_run(session)
    security_id = None if run is None else run.security_ids.get(ticker)
    bars = None
    day = None
    drop = None
    if run is not None and security_id is not None:
        bars = load_bars(session, run.run_id, security_id)
        day = bars.days[-1] if bars.days else None
        drop = None if day is None else _market_drop(session, run, bars, day)
    cik = cik_for_symbol(session, ticker)
    row = None if cik is None else session.get(CompanyMaterials, cik)
    return PublicMaterials(
        day=day,
        price=_price_values(session, run, bars, day),
        drop=drop,
        company=_company_values(row, None, None, None),
        row=row,
        cik=cik,
    )


def _drawdown(
    session: Session,
    run: PriceRun | None,
    row: signals_repo.StoredEvaluation | None,
    *,
    cik: int | None,
    materials: CompanyMaterials | None,
) -> Drawdown | None:
    if row is None or row.high_date is None:
        return None
    signal = row.signals.get(SignalKind.DRAWDOWN.value)
    if not isinstance(signal, dict) or signal.get("state") != SignalState.FIRED.value:
        return None
    spy_change = None
    if run is not None:
        spy = load_bars(session, run.run_id, run.security_ids[BENCHMARK_SYMBOL])
        start, end = spy.splits.get(row.high_date), spy.splits.get(row.trade_date)
        if start is not None and end is not None and start > 0:
            spy_change = end / start - 1
    filings = () if cik is None else load_filings(session, cik, after=row.high_date)
    return Drawdown(
        high_date=row.high_date,
        trade_date=row.trade_date,
        spy_change=spy_change,
        filings=filings,
        filings_from=filings_start(materials),
        cik=cik,
    )


def load_holding_materials(
    session: Session, instrument: StoredInstrument, signals: HoldingSignals, *, now: datetime
) -> HoldingMaterials:
    """1 銘柄の材料。`now` は呼ぶ側の形をそろえるための引数（値は判定の行の日で決まる）。"""
    run = load_run(session)
    security_id = None if run is None else run.security_ids.get(instrument.ticker)
    bars = None
    if run is not None and security_id is not None:
        bars = load_bars(session, run.run_id, security_id)
    security = None if security_id is None else session.get(Security, security_id)
    is_etf = instrument.kind is SecurityKind.ETF or (security is not None and security.is_etf)

    row = signals_repo.latest_evaluation(session, instrument.id, instrument.run_no)
    day = signals.trade_date
    close = None if row is None else Fraction(row.close_micros, _MICROS)

    cik = None if is_etf else cik_for_symbol(session, instrument.ticker)
    materials = None if cik is None else session.get(CompanyMaterials, cik)
    return HoldingMaterials(
        is_etf=is_etf,
        price=_price_values(session, run, bars, day),
        company=_company_values(materials, bars, day, close),
        drawdown=_drawdown(session, run, row, cik=cik, materials=materials),
    )
