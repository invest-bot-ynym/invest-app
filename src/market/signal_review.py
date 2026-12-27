"""出た合図の、その後の値動きを集める（作り直し② C 部 Task 11。DB には書かない・株価は取らない）。

起点は合図の日の判定の行の終値。終わりは、同じ売買をまだ持っていればいちばん新しい判定の行の終値、
売っていれば売値。分割があってもずれないように、それぞれの終値を「買値をその日の株数の基準に直した値」で
割ってから比べる。起点と終わりで判定の回が違う・どれかの値が無いときは None（データ不足）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from fractions import Fraction

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.analysis.signals import SignalKind
from src.domain.types import InstrumentStatus
from src.storage.models import ClosedTrade, DailyEvaluation, Instrument, SignalEvent

SIGNAL_REVIEW_LIMIT = 20


@dataclass(frozen=True)
class SignalReviewLine:
    symbol: str | None  # None は、記録だけが残って銘柄が無い
    kind: SignalKind
    occurred_on: date
    decision: str | None  # keep・sell・None
    move: Fraction | None  # 合図の日の終値からの %


def _evaluation_on(session: Session, event: SignalEvent) -> DailyEvaluation | None:
    """合図の日の、その回の判定の行。"""
    return session.scalars(
        select(DailyEvaluation).where(
            DailyEvaluation.instrument_id == event.instrument_id,
            DailyEvaluation.run_no == event.run_no,
            DailyEvaluation.trade_date == event.occurred_on,
        )
    ).first()


def _relative(close_micros: int | None, value_micros: int | None) -> Fraction | None:
    """終値 ÷ その日の基準に直した買値。"""
    if not close_micros or not value_micros:
        return None
    return Fraction(close_micros, value_micros)


def _held_end(session: Session, event: SignalEvent, instrument: Instrument) -> Fraction | None:
    """まだ持っている売買の終わり（いちばん新しい判定の行）。回が替わっていれば None。"""
    if instrument.run_no != event.run_no:
        return None
    row = session.scalars(
        select(DailyEvaluation)
        .where(
            DailyEvaluation.instrument_id == instrument.id,
            DailyEvaluation.run_no == instrument.run_no,
        )
        .order_by(DailyEvaluation.trade_date.desc())
        .limit(1)
    ).first()
    return None if row is None else _relative(row.close_micros, row.entry_value_micros)


def _sold_end(
    session: Session, event: SignalEvent, instrument: Instrument, base: DailyEvaluation
) -> Fraction | None:
    """売った売買の終わり（売値）。起点の値は、売った日の基準に直して記録に残したもの。"""
    trade = session.scalars(
        select(ClosedTrade).where(
            ClosedTrade.ticker == instrument.ticker, ClosedTrade.position_no == event.position_no
        )
    ).first()
    if trade is None or trade.exit_date < event.occurred_on:
        return None
    # その売買の最後の回。売ってから持ち直していなければ、銘柄の今の回がそれ（判定の行が無い回も分かる）
    last_run = (
        instrument.run_no
        if instrument.position_no == event.position_no
        else session.scalar(
            select(func.max(DailyEvaluation.run_no)).where(
                DailyEvaluation.instrument_id == instrument.id,
                DailyEvaluation.position_no == event.position_no,
            )
        )
    )
    if last_run != event.run_no:
        return None
    if trade.segment_entry_date is None:
        return _relative(trade.exit_price_micros, trade.entry_value_at_exit_micros)
    # 付け替えた後に持ち直した売買: 付け替える前の行は、起点の基準が違う
    if base.segment != trade.segment or event.occurred_on < trade.segment_entry_date:
        return None
    return _relative(trade.exit_price_micros, trade.segment_entry_value_at_exit_micros)


def _move(session: Session, event: SignalEvent, instrument: Instrument) -> Fraction | None:
    base = _evaluation_on(session, event)
    if base is None:
        return None
    start = _relative(base.close_micros, base.entry_value_micros)
    holding = (
        instrument.status == InstrumentStatus.HOLDING.value
        and instrument.position_no == event.position_no
    )
    end = (
        _held_end(session, event, instrument)
        if holding
        else _sold_end(session, event, instrument, base)
    )
    return None if start is None or end is None else end / start - 1


def load_signal_review(
    session: Session, *, limit: int = SIGNAL_REVIEW_LIMIT
) -> tuple[SignalReviewLine, ...]:
    """合図の記録を新しい順に `limit` 件まで。"""
    events = session.scalars(
        select(SignalEvent)
        .order_by(SignalEvent.occurred_on.desc(), SignalEvent.id.desc())
        .limit(limit)
    ).all()
    lines = []
    for event in events:
        instrument = session.get(Instrument, event.instrument_id)
        lines.append(
            SignalReviewLine(
                symbol=None if instrument is None else instrument.ticker,
                kind=SignalKind(event.kind),
                occurred_on=event.occurred_on,
                decision=event.decision,
                move=None if instrument is None else _move(session, event, instrument),
            )
        )
    return tuple(lines)
