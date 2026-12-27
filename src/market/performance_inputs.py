"""成績の画面に出す値を、売買の記録と端末の日足から集める（作り直し② C 部 Task 10。DB には書かない）。

- rotation の売買: 枠に入ってから、売るか別の枠へ付け替えるまでを 1 回と数える。値は、記録に残した
  「終わりの日の株数の基準に直した値」だけを使う（売った銘柄の日足は要らない）。直した値が無ければ「データ不足」
- 持っている銘柄: 買った日と買値から数える。core だけ配当込み、ほかは株価だけ。同じ期間・同じ種類の VTI と並べる
- VTI は端末にある日足で、始まりか終わりの日の足が無ければ None（近い日の値で代えない）
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from fractions import Fraction

from sqlalchemy.orm import Session

from src.analysis.judgement import Check
from src.analysis.performance import (
    RotationTrade,
    WinLoss,
    after_costs,
    brake,
    compound,
    known,
    net_yield,
    trade_return,
    win_loss,
)
from src.analysis.price_materials import core_total_return
from src.analysis.segments import Segment
from src.domain.types import InstrumentStatus, Settings
from src.market.holding_materials import dividend_yield_on
from src.market.signal_inputs import COMPARE_SYMBOL, load_bars, load_closes, load_run
from src.storage import signals_repo
from src.storage.instruments_repo import StoredInstrument, list_instruments
from src.storage.models import CompanyMaterials
from src.storage.positions_repo import (
    all_segment_changes,
    all_trades,
    entry_value_on,
)
from src.storage.securities_repo import cik_for_symbol
from src.storage.settings_repo import load_settings

_MICROS = 1_000_000
_MILLI_PCT = 100_000


@dataclass(frozen=True)
class TradeLine:
    trade: RotationTrade
    ret: Fraction | None  # 株価だけの %
    vti: Fraction | None  # 同じ期間の VTI（株価だけ）
    net: Fraction | None  # 手数料と税を仮定した値


@dataclass(frozen=True)
class HoldingLine:
    symbol: str
    segment: Segment
    start: date | None
    ret: Fraction | None
    vti: Fraction | None
    total_return: bool  # True なら ret と vti は配当込み
    gross_yield: Fraction | None = None  # core だけ
    net_yield: Fraction | None = None


@dataclass(frozen=True)
class Performance:
    trades: tuple[TradeLine, ...]  # 終わった順（古い順）
    record: WinLoss
    brake: Check
    compounded: Fraction | None
    compounded_vti: Fraction | None
    compounded_net: Fraction | None
    holdings: tuple[HoldingLine, ...]
    as_of: date | None  # 端末の株価の最新の取引日


def _dollars(micros: int | None) -> Fraction | None:
    return None if micros is None else Fraction(micros, _MICROS)


def rotation_trades(session: Session) -> tuple[RotationTrade, ...]:
    """終わった rotation の区間（終わった順）。まだ持っている区間は入れない。"""
    found = [
        RotationTrade(
            symbol=change.ticker,
            start=change.from_entry_date,
            end=change.changed_on,
            start_value=_dollars(change.from_entry_value_at_change_micros),
            end_value=_dollars(change.close_micros),
        )
        for change in all_segment_changes(session)
        if change.from_segment == Segment.ROTATION.value
    ]
    for trade in all_trades(session):
        if trade.segment != Segment.ROTATION.value:
            continue
        moved_in = trade.segment_entry_date is not None
        found.append(
            RotationTrade(
                symbol=trade.ticker,
                start=trade.segment_entry_date if moved_in else trade.entry_date,
                end=trade.exit_date,
                start_value=_dollars(
                    trade.segment_entry_value_at_exit_micros
                    if moved_in
                    else trade.entry_value_at_exit_micros
                ),
                end_value=_dollars(trade.exit_price_micros),
            )
        )
    return tuple(sorted(found, key=lambda t: (t.end, t.start or t.end, t.symbol)))


def _change(closes: Mapping[date, Fraction], start: date | None, end: date | None) -> Fraction | None:
    """終値の並びから、start の終値を起点にした end までの %。どちらかの日の足が無ければ None。"""
    if start is None or end is None or start > end:
        return None
    first, last = closes.get(start), closes.get(end)
    return None if first is None or last is None or first <= 0 else last / first - 1


def _total_closes(
    session: Session, run_id: int, security_id: int, good: Mapping[date, Fraction]
) -> dict[date, Fraction]:
    """配当込みの終値。誤りと分かった足の日（`good` に無い日）は外す。"""
    closes = load_closes(session, run_id, security_id, "all")
    return {day: close for day, close in closes.items() if day in good}


def _trade_lines(
    trades: tuple[RotationTrade, ...], vti: Mapping[date, Fraction], settings: Settings
) -> tuple[TradeLine, ...]:
    cost = Fraction(settings.trade_cost_milli_pct, _MILLI_PCT)
    tax = Fraction(settings.gain_tax_milli_pct, _MILLI_PCT)
    lines = []
    for trade in trades:
        ret = trade_return(trade)
        net = None if ret is None else after_costs(ret, one_way_cost=cost, gain_tax=tax)
        lines.append(TradeLine(trade, ret, _change(vti, trade.start, trade.end), net))
    return tuple(lines)


def _compounded(values: list[Fraction | None]) -> Fraction | None:
    found = known(values)
    return compound(found) if found else None


def _price_return(session: Session, instrument: StoredInstrument) -> tuple[date | None, Fraction | None]:
    """（最新の判定の日, 買値からの %）。買値は、判定の日の株数の基準に直して比べる。"""
    row = signals_repo.latest_evaluation(session, instrument.id, instrument.run_no)
    if row is None:
        return None, None
    value = entry_value_on(session, instrument, row)
    return row.trade_date, None if not value else Fraction(row.close_micros) / value - 1


def load_brake(session: Session) -> Check:
    """ブレーキの判定だけ（ホーム用。保有の足や会社の材料は読まない）。`load_performance` と同じ値になる。"""
    trades = rotation_trades(session)
    vti: dict[date, Fraction] = {}
    run = load_run(session) if trades else None
    vti_id = None if run is None else run.security_ids.get(COMPARE_SYMBOL)
    if run is not None and vti_id is not None:
        vti = load_bars(session, run.run_id, vti_id).splits
    return brake(list(trades), [_change(vti, trade.start, trade.end) for trade in trades])


def load_performance(session: Session) -> Performance:
    settings = load_settings(session)
    run = load_run(session)
    vti_id = None if run is None else run.security_ids.get(COMPARE_SYMBOL)
    vti: dict[date, Fraction] = {}
    vti_total: dict[date, Fraction] = {}
    if run is not None and vti_id is not None:
        vti = load_bars(session, run.run_id, vti_id).splits
        vti_total = _total_closes(session, run.run_id, vti_id, vti)

    def core_line(instrument: StoredInstrument) -> HoldingLine:
        start, price = instrument.entry_date, _dollars(instrument.entry_price_micros)
        ret = vti_ret = gross = None
        security_id = None if run is None else run.security_ids.get(instrument.ticker)
        if run is not None and security_id is not None:
            bars = load_bars(session, run.run_id, security_id)
            total = _total_closes(session, run.run_id, security_id, bars.splits)
            end = run.latest
            factor = None if start is None else bars.ratios.get(start)
            if start is not None and price and factor and end in total and end in bars.splits:
                ret = core_total_return(
                    [(day, close) for day, close in total.items() if day <= end],
                    [(day, bars.splits[day]) for day in bars.days],
                    buy_date=start,
                    buy_price=price / factor,
                )
            vti_ret = _change(vti_total, start, end)
            cik = cik_for_symbol(session, instrument.ticker)
            materials = None if cik is None else session.get(CompanyMaterials, cik)
            if materials is not None:
                gross = dividend_yield_on(materials, bars, end, bars.raw.get(end))
        return HoldingLine(
            symbol=instrument.ticker,
            segment=instrument.segment,
            start=start,
            ret=ret,
            vti=vti_ret,
            total_return=True,
            gross_yield=gross,
            net_yield=None
            if gross is None
            else net_yield(
                gross,
                us_tax=Fraction(settings.dividend_tax_us_milli_pct, _MILLI_PCT),
                jp_tax=Fraction(settings.dividend_tax_jp_milli_pct, _MILLI_PCT),
            ),
        )

    def price_line(instrument: StoredInstrument) -> HoldingLine:
        end, ret = _price_return(session, instrument)
        return HoldingLine(
            symbol=instrument.ticker,
            segment=instrument.segment,
            start=instrument.entry_date,
            ret=ret,
            vti=_change(vti, instrument.entry_date, end),
            total_return=False,
        )

    lines = _trade_lines(rotation_trades(session), vti, settings)
    holdings = [i for i in list_instruments(session) if i.status is InstrumentStatus.HOLDING]
    order = list(Segment)
    holdings.sort(key=lambda i: (order.index(i.segment), i.ticker))
    return Performance(
        trades=lines,
        record=win_loss([line.ret for line in lines]),
        brake=brake([line.trade for line in lines], [line.vti for line in lines]),
        compounded=_compounded([line.ret for line in lines]),
        compounded_vti=_compounded([line.vti for line in lines]),
        compounded_net=_compounded([line.net for line in lines]),
        holdings=tuple(
            core_line(i) if i.segment is Segment.CORE else price_line(i) for i in holdings
        ),
        as_of=None if run is None else run.latest,
    )
