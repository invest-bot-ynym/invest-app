"""持っている銘柄の 5 つの操作（合図への判断・全部売った・枠の付け替え・持ち始める・取り消し。作り直し② B 部）。

公開の関数は 1 つの操作を 1 つのトランザクションで残し、最後に commit する。
状態に合わない操作は `PositionError`（画面にそのまま出せる日本語）を上げ、何も書かない。
`now` は naive UTC（時差つきなら UTC にしてから使う）。株価の DB は読まず、判定の行（`daily_evaluations`）の値を使う。
"""

from datetime import UTC, date, datetime
from fractions import Fraction

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.analysis.segments import Segment
from src.analysis.signals import SignalKind
from src.domain.rule_changes import InstrumentRuleState, instrument_rule_changes
from src.domain.types import EntryPriceSource, InstrumentStatus, SecurityKind
from src.market.us_market_calendar import expected_bar_date
from src.market.us_market_time import to_new_york
from src.storage import signals_repo, theses_repo
from src.storage.instruments_repo import (
    StoredInstrument,
    get_instrument,
    next_position_no,
    segment_basis,
)
from src.storage.models import ClosedTrade, Instrument, SegmentChange, SignalEvent
from src.storage.rule_changes_repo import add_rule_changes
from src.storage.theses_repo import CloseReason

# 付け替えを認める向き（枠の設計 6 章）。ここに無い向きは拒む
ALLOWED_DIRECTIONS: dict[Segment, tuple[Segment, ...]] = {
    Segment.CORE: (),
    Segment.ROTATION: (Segment.MULTIBAGGER,),
    Segment.MULTIBAGGER: (Segment.ROTATION, Segment.CORE),
}

NO_FRESH_ROW = "新しい株価が入ってから、枠を変えてください"
THESIS_REQUIRED = "multibagger へ移すには、先に仮説を作ってください"
THESIS_NOT_CHOSEN = "「候補の時の仮説を使う」に印を付けるか、先に新しい仮説を作ってください"
UNDO_SEGMENT_REASON = "付け替えの取り消し"

_LATER_OPERATION = "この後に別の操作をしているので、取り消せません"
_STALE_SCREEN = "この画面を開いた後に記録が変わりました。開き直して確かめてください"


class PositionError(Exception):
    """今の状態ではできない操作。文は画面にそのまま出す。"""


def _naive_utc(now: datetime) -> datetime:
    return now if now.tzinfo is None else now.astimezone(UTC).replace(tzinfo=None)


def _round(value: Fraction) -> int:
    """保存のときだけ丸める（値は正。半分は切り上げ）。"""
    return int(value + Fraction(1, 2))


def _row_of(session: Session, instrument_id: int, status: InstrumentStatus) -> Instrument:
    row = session.get(Instrument, instrument_id)
    if row is None or row.status != status.value:
        raise PositionError(
            "保有銘柄ではありません"
            if status is InstrumentStatus.HOLDING
            else "候補の銘柄ではありません"
        )
    return row


def _stored(session: Session, instrument_id: int) -> StoredInstrument:
    stored = get_instrument(session, instrument_id)
    assert stored is not None  # 呼ぶ前に行を引いている
    return stored


def rotation_holdings(session: Session, *, exclude_id: int | None = None) -> int:
    """rotation の保有の数（`exclude_id` の銘柄は数えない）。"""
    query = select(Instrument.id).where(
        Instrument.status == InstrumentStatus.HOLDING.value,
        Instrument.segment == Segment.ROTATION.value,
    )
    if exclude_id is not None:
        query = query.where(Instrument.id != exclude_id)
    return len(session.scalars(query).all())


def fresh_evaluation(
    session: Session, instrument: StoredInstrument, now: datetime
) -> signals_repo.StoredEvaluation | None:
    """今の回の最新の判定。取引日が今の確定しているはずの日でなければ None（古い値で付け替えない）。"""
    row = signals_repo.latest_evaluation(session, instrument.id, instrument.run_no)
    if row is None or row.trade_date != expected_bar_date(_naive_utc(now)):
        return None
    return row


def open_events(
    session: Session, instrument: StoredInstrument
) -> tuple[signals_repo.StoredEvent, ...]:
    """今の回の、続いている合図（新しい順）。"""
    return tuple(
        event
        for event in signals_repo.events_for(session, instrument.id)
        if event.run_no == instrument.run_no and event.resolved_on is None
    )


# ---- 合図への判断 ----


def current_event(
    session: Session, instrument: StoredInstrument, event_id: int
) -> SignalEvent | None:
    """判断を入れられる合図（保有中の銘柄の、今の回のもの）。それ以外は None。"""
    if instrument.status is not InstrumentStatus.HOLDING:
        return None
    event = session.get(SignalEvent, event_id)
    if event is None or event.instrument_id != instrument.id or event.run_no != instrument.run_no:
        return None
    return event


def decide_signal(
    session: Session, instrument: StoredInstrument, event_id: int, decision: str, *, now: datetime
) -> None:
    """判断と日時を合図の行に入れる（入れ直せる。後のほうが残る）。"""
    event = current_event(session, instrument, event_id)
    if event is None:
        raise PositionError("その合図はありません")
    level: Fraction | None = None
    if event.kind == SignalKind.DRAWDOWN.value:
        row = signals_repo.latest_evaluation(session, instrument.id, instrument.run_no)
        if row is not None and row.high_micros:
            level = Fraction(row.close_micros, row.high_micros) - 1
    signals_repo.set_decision(
        session, event_id, decision, decided_at=_naive_utc(now), level=level
    )
    session.commit()


# ---- 全部売った ----


def entry_value_on(
    session: Session, instrument: StoredInstrument, row: signals_repo.StoredEvaluation
) -> Fraction | None:
    """買値を、判定の行の日の株数の基準に直した値（マイクロ）。分からなければ None。

    `row` は今の回の行。付け替えた保有は、行の値が枠に入った基準の値のことなので、
    付け替えの記録を古い順にたどって買値を出す。
    """
    if row.entry_value_micros is None:
        return None
    if instrument.segment_entry_date is None:
        return Fraction(row.entry_value_micros)
    if instrument.entry_price_micros is None:
        return None  # 買値を空にした。付け替えの記録には、直す前の買値が残っている
    basis = segment_basis(instrument)[1]
    changes = session.scalars(
        select(SegmentChange)
        .where(
            SegmentChange.ticker == instrument.ticker,
            SegmentChange.position_no == instrument.position_no,
        )
        .order_by(SegmentChange.changed_on, SegmentChange.id)
    ).all()
    if not basis or not changes or changes[0].from_entry_value_at_change_micros is None:
        return None
    value = Fraction(changes[0].from_entry_value_at_change_micros)
    for change in changes[1:]:
        before, after = change.from_entry_value_micros, change.from_entry_value_at_change_micros
        if not before or after is None:
            return None
        value *= Fraction(after, before)
    return value * Fraction(row.entry_value_micros, basis)


def _values_at_exit(
    session: Session, instrument: StoredInstrument, exit_date: date
) -> tuple[int | None, int | None]:
    """（買値, 枠に入った基準の値）を、売った日の株数の基準に直した値。分からなければ None。

    売った日より前の行が無い（登録した日より前に売っていた）ときは、いちばん新しい行の値が起点の値のまま
    （＝その間に分割が無い）なら使う。分割があれば、売った日の基準が分からないので None。
    """
    row = signals_repo.evaluation_on_or_before(
        session, instrument.id, instrument.run_no, exit_date
    )
    if row is None:
        row = signals_repo.latest_evaluation(session, instrument.id, instrument.run_no)
        if row is not None and row.entry_value_micros != segment_basis(instrument)[1]:
            return None, None
    if row is None or row.entry_value_micros is None:
        return None, None
    value = entry_value_on(session, instrument, row)
    segment_value = None if instrument.segment_entry_date is None else row.entry_value_micros
    return None if value is None else _round(value), segment_value


def sell_all(
    session: Session,
    instrument_id: int,
    *,
    exit_date: date,
    exit_price_micros: int | None,
    exit_price_source: EntryPriceSource | None,
    signal_kind: str | None,
    now: datetime,
) -> None:
    """売買を `closed_trades` に写し、続いている合図を閉じて、銘柄を候補へ戻す。"""
    row = _row_of(session, instrument_id, InstrumentStatus.HOLDING)
    instrument = _stored(session, instrument_id)
    events = open_events(session, instrument)
    if signal_kind is not None and signal_kind not in {e.kind for e in events}:
        raise PositionError(_STALE_SCREEN)
    if instrument.entry_date is not None and exit_date < instrument.entry_date:
        raise PositionError("売った日は買った日以降にしてください")
    entry_value, segment_value = _values_at_exit(session, instrument, exit_date)
    stamp = _naive_utc(now)
    session.add(
        ClosedTrade(
            ticker=row.ticker,
            name=row.name,
            kind=row.kind,
            segment=row.segment,
            position_no=row.position_no,
            entry_date=row.entry_date,
            entry_price_micros=row.entry_price_micros,
            entry_price_source=row.entry_price_source,
            entry_value_at_exit_micros=entry_value,
            exit_date=exit_date,
            exit_price_micros=exit_price_micros,
            exit_price_source=None if exit_price_source is None else exit_price_source.value,
            exit_signal_kind=signal_kind,
            segment_entry_date=row.segment_entry_date,
            segment_entry_value_micros=row.segment_entry_value_micros,
            segment_entry_value_at_exit_micros=segment_value,
            closed_at=stamp,
        )
    )
    for event in events:
        assert event.id is not None  # DB から読んだ行
        signals_repo.resolve_event(session, event.id, exit_date)
    theses_repo.close_all(session, instrument_id, reason=CloseReason.SOLD, stamp=stamp)
    row.status = InstrumentStatus.CANDIDATE.value
    row.entry_date = None
    row.entry_price_micros = None
    row.entry_price_source = None
    row.segment_entry_date = None
    row.segment_entry_value_micros = None
    row.updated_at = stamp
    session.commit()


# ---- 枠の付け替え ----


def _record_segment(
    session: Session, row: Instrument, before: Segment, *, reason: str | None, stamp: datetime
) -> None:
    add_rule_changes(
        session,
        instrument_rule_changes(
            InstrumentRuleState(segment=before),
            InstrumentRuleState(segment=Segment(row.segment)),
            instrument_id=row.id,
            symbol=row.ticker,
            reason=reason,
        ),
        occurred_at=stamp,
    )


def change_segment(
    session: Session,
    instrument_id: int,
    *,
    to_segment: Segment,
    reason: str,
    now: datetime,
    use_candidate_thesis: bool = False,
) -> None:
    """付け替えの日 = 最新の判定の日、基準の値 = その日の終値。前の枠の合図は閉じる。

    multibagger へは、今の保有の仮説が要る。無ければ、`use_candidate_thesis` のときに候補の時の仮説を写す。
    ETF には仮説を当てないので、求めない。
    """
    row = _row_of(session, instrument_id, InstrumentStatus.HOLDING)
    instrument = _stored(session, instrument_id)
    before = instrument.segment
    if to_segment not in ALLOWED_DIRECTIONS[before]:
        raise PositionError("その枠へは変えられません")
    carry_thesis = (
        to_segment is Segment.MULTIBAGGER
        and instrument.kind is not SecurityKind.ETF
        and theses_repo.current_thesis(session, instrument_id, instrument.position_no) is None
    )
    if carry_thesis and theses_repo.current_thesis(session, instrument_id, 0) is None:
        raise PositionError(THESIS_REQUIRED)
    if carry_thesis and not use_candidate_thesis:
        raise PositionError(THESIS_NOT_CHOSEN)
    evaluation = fresh_evaluation(session, instrument, now)
    if evaluation is None:
        raise PositionError(NO_FRESH_ROW)
    basis_date, basis_value = segment_basis(instrument)
    stamp = _naive_utc(now)
    if carry_thesis and not theses_repo.carry(
        session, instrument_id, to_position=instrument.position_no, stamp=stamp
    ):
        raise PositionError(THESIS_REQUIRED)  # 今の番号に読めない仮説が残っている（作り直せば進める）
    session.add(
        SegmentChange(
            ticker=row.ticker,
            position_no=row.position_no,
            changed_on=evaluation.trade_date,
            from_segment=before.value,
            to_segment=to_segment.value,
            reason=reason,
            close_micros=evaluation.close_micros,
            from_entry_date=basis_date,
            from_entry_value_micros=basis_value,
            from_entry_value_at_change_micros=evaluation.entry_value_micros,
            created_at=stamp,
        )
    )
    signals_repo.start_new_run(session, row, day=evaluation.trade_date, drop_undecided=False)
    row.segment = to_segment.value
    row.segment_entry_date = evaluation.trade_date
    row.segment_entry_value_micros = evaluation.close_micros
    row.updated_at = stamp
    _record_segment(session, row, before, reason=reason, stamp=stamp)
    session.commit()


# ---- 持ち始める ----


def hold(
    session: Session,
    instrument_id: int,
    *,
    segment: Segment,
    entry_date: date | None,
    entry_price_micros: int | None,
    entry_price_source: EntryPriceSource | None,
    now: datetime,
) -> None:
    """候補を保有にする。売買の番号と判定の回を進める。"""
    row = _row_of(session, instrument_id, InstrumentStatus.CANDIDATE)
    before = Segment(row.segment)
    stamp = _naive_utc(now)
    signals_repo.start_new_run(session, row, day=to_new_york(stamp).date(), drop_undecided=False)
    row.position_no = next_position_no(session, row.ticker)
    row.status = InstrumentStatus.HOLDING.value
    row.segment = segment.value
    row.entry_date = entry_date
    row.entry_price_micros = entry_price_micros
    row.entry_price_source = None if entry_price_source is None else entry_price_source.value
    row.updated_at = stamp
    _record_segment(session, row, before, reason=None, stamp=stamp)
    if segment is Segment.MULTIBAGGER:
        theses_repo.carry(session, instrument_id, to_position=row.position_no, stamp=stamp)
    session.commit()


# ---- 成績の元の記録（読むだけ） ----


def all_trades(session: Session) -> tuple[ClosedTrade, ...]:
    """売り終えた売買の全部（売った日の古い順）。"""
    return tuple(
        session.scalars(select(ClosedTrade).order_by(ClosedTrade.exit_date, ClosedTrade.id))
    )


def all_segment_changes(session: Session) -> tuple[SegmentChange, ...]:
    """枠の付け替えの全部（付け替えた日の古い順）。"""
    return tuple(
        session.scalars(select(SegmentChange).order_by(SegmentChange.changed_on, SegmentChange.id))
    )


# ---- 取り消し（直前の 1 回だけ。判断 30） ----


def latest_trade(session: Session, ticker: str) -> ClosedTrade | None:
    """その ticker のいちばん新しい売買。"""
    return session.scalars(
        select(ClosedTrade)
        .where(ClosedTrade.ticker == ticker)
        .order_by(ClosedTrade.position_no.desc())
        .limit(1)
    ).first()


def undoable_trade(session: Session, instrument: StoredInstrument) -> ClosedTrade | None:
    """取り消せる売却。銘柄が候補で、売買の番号がいちばん新しい売買と同じときだけ。"""
    trade = latest_trade(session, instrument.ticker)
    if (
        instrument.status is not InstrumentStatus.CANDIDATE
        or trade is None
        or trade.position_no != instrument.position_no
    ):
        return None
    return trade


def _restored_segment_entry(
    day: date | None, value: int | None, row: Instrument
) -> tuple[date | None, int | None]:
    """記録の起点が買った日・買値と同じ（または欠けている）なら、付け替えていない形（NULL）に戻す。

    買値を空にした保有では、記録に直す前の買値が残っているので、日だけで見る。
    """
    if day is None or value is None:
        return None, None
    if day == row.entry_date and row.entry_price_micros in (None, value):
        return None, None
    return day, value


def undo_sold(session: Session, instrument_id: int, *, position_no: int, now: datetime) -> None:
    """売った記録を消して、保有へ戻す。`position_no` は画面に出ていた売買の番号。"""
    row = session.get(Instrument, instrument_id)
    if row is None:
        raise PositionError("その銘柄はありません")
    instrument = _stored(session, instrument_id)
    if latest_trade(session, instrument.ticker) is None:
        raise PositionError("取り消せる売却がありません")
    trade = undoable_trade(session, instrument)
    if trade is None:
        raise PositionError(_LATER_OPERATION)
    if trade.position_no != position_no:
        raise PositionError(_STALE_SCREEN)
    stamp = _naive_utc(now)
    signals_repo.start_new_run(session, row, day=to_new_york(stamp).date(), drop_undecided=False)
    row.status = InstrumentStatus.HOLDING.value
    row.segment = trade.segment
    row.entry_date = trade.entry_date
    row.entry_price_micros = trade.entry_price_micros
    row.entry_price_source = trade.entry_price_source
    row.segment_entry_date, row.segment_entry_value_micros = _restored_segment_entry(
        trade.segment_entry_date, trade.segment_entry_value_micros, row
    )
    row.updated_at = stamp
    theses_repo.reopen_sold(session, instrument_id, closed_at=trade.closed_at)
    session.delete(trade)
    session.commit()


def latest_segment_change(session: Session, ticker: str, position_no: int) -> SegmentChange | None:
    """その売買の、いちばん新しい付け替え。"""
    return session.scalars(
        select(SegmentChange)
        .where(SegmentChange.ticker == ticker, SegmentChange.position_no == position_no)
        .order_by(SegmentChange.changed_on.desc(), SegmentChange.id.desc())
        .limit(1)
    ).first()


def undo_segment_change(
    session: Session, instrument_id: int, *, position_no: int, changed_on: date, now: datetime
) -> None:
    """直前の付け替えを戻して、その記録を消す。`position_no`・`changed_on` は画面に出ていた記録のもの。"""
    row = session.get(Instrument, instrument_id)
    if row is None:
        raise PositionError("その銘柄はありません")
    if row.status != InstrumentStatus.HOLDING.value:
        raise PositionError("この後に全部売っているので、取り消せません")
    change = latest_segment_change(session, row.ticker, row.position_no)
    if change is None:
        raise PositionError("取り消せる枠の変更がありません")
    if row.segment != change.to_segment:
        raise PositionError(_LATER_OPERATION)
    if (change.position_no, change.changed_on) != (position_no, changed_on):
        raise PositionError(_STALE_SCREEN)
    stamp = _naive_utc(now)
    signals_repo.start_new_run(session, row, day=to_new_york(stamp).date(), drop_undecided=False)
    before = Segment(row.segment)
    row.segment = change.from_segment
    row.segment_entry_date, row.segment_entry_value_micros = _restored_segment_entry(
        change.from_entry_date, change.from_entry_value_micros, row
    )
    row.updated_at = stamp
    _record_segment(session, row, before, reason=UNDO_SEGMENT_REASON, stamp=stamp)
    session.delete(change)
    session.commit()
