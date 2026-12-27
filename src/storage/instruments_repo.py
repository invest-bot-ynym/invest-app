"""登録銘柄の読み書き。Decimal 文字列・セント整数・naive UTC の変換はここだけ。"""

from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from fractions import Fraction

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from src.analysis.segments import Segment
from src.domain.rule_changes import InstrumentRuleState, instrument_rule_changes
from src.domain.types import EntryPriceSource, InstrumentStatus, SecurityKind
from src.market.us_market_time import to_new_york
from src.storage.models import (
    AnalysisAnswer,
    AnalysisPrompt,
    ClosedTrade,
    DailyEvaluation,
    EarningsDate,
    FilingMemo,
    Instrument,
    RotationSnapshot,
    SegmentChange,
    SignalEvent,
    Thesis,
)
from src.storage.rule_changes_repo import add_rule_changes
from src.storage.signals_repo import start_new_run

_MICROS = Decimal("1000000")


@dataclass(frozen=True)
class StoredInstrument:
    """リポジトリが返す1銘柄。ドメイン型（Holding / Candidate）への写像は
    実データ化機能で行う（instruments 仕様 2章）。"""

    id: int
    ticker: str
    name: str
    kind: SecurityKind
    # 枠。候補では「買うならどの枠か」の想定
    segment: Segment
    status: InstrumentStatus
    # 買った日・1 株の買値（マイクロ単位の整数）・買値の出どころ。候補は 3 つとも None
    entry_date: date | None
    entry_price_micros: int | None
    entry_price_source: EntryPriceSource | None
    # 何回目の売買か・判定の回（候補で一度も持っていなければ 0）
    position_no: int
    run_no: int
    # 枠を付け替えた保有だけが持つ。読むときは segment_basis を通す
    segment_entry_date: date | None
    segment_entry_value_micros: int | None
    # 登録した日時（naive UTC）
    created_at: datetime
    # 投資理由・継続条件・見直し条件・売却理由（自由文・任意。4a）。空文字は無く、
    # 未記入は None（リポジトリが空文字を None に正規化して保存する）
    thesis: str | None = None
    hold_conditions: str | None = None
    review_conditions: str | None = None
    exit_reasons: str | None = None


def _now_naive_utc(now: datetime | None) -> datetime:
    """naive は UTC とみなす（settings_repo と同じ規約）。"""
    aware = now or datetime.now(UTC)
    if aware.tzinfo is None:
        return aware
    return aware.astimezone(UTC).replace(tzinfo=None)


def _to_stored(row: Instrument) -> StoredInstrument:
    return StoredInstrument(
        id=row.id,
        ticker=row.ticker,
        name=row.name,
        kind=SecurityKind(row.kind),
        segment=Segment(row.segment),
        status=InstrumentStatus(row.status),
        entry_date=row.entry_date,
        entry_price_micros=row.entry_price_micros,
        entry_price_source=(
            EntryPriceSource(row.entry_price_source)
            if row.entry_price_source is not None
            else None
        ),
        position_no=row.position_no,
        run_no=row.run_no,
        segment_entry_date=row.segment_entry_date,
        segment_entry_value_micros=row.segment_entry_value_micros,
        created_at=row.created_at,
        thesis=row.thesis,
        hold_conditions=row.hold_conditions,
        review_conditions=row.review_conditions,
        exit_reasons=row.exit_reasons,
    )


def segment_basis(instrument: StoredInstrument) -> tuple[date | None, int | None]:
    """今の枠の起点（日と 1 株の値）。付け替えた保有は枠に入った日と基準の値、それ以外は買った日と買値。"""
    if instrument.segment_entry_date is not None:
        return instrument.segment_entry_date, instrument.segment_entry_value_micros
    return instrument.entry_date, instrument.entry_price_micros


def next_position_no(session: Session, ticker: str) -> int:
    """次の売買の番号。銘柄を消して登録し直しても、売り終えた売買と番号が重ならないようにする。"""
    last = session.scalar(
        select(func.max(ClosedTrade.position_no)).where(ClosedTrade.ticker == ticker)
    )
    return 1 if last is None else last + 1


def ticker_has_other_trades(session: Session, stored: StoredInstrument, ticker: str) -> bool:
    """`stored` をこの ticker に直すと、別の銘柄の売った記録と番号が重なるか。

    保有は、次に売ったときの番号が既にあるか。候補は、同じ番号の売買が別の名前か（「売却の取り消し」が、
    別の銘柄の記録を拾うため。打ち間違えた ticker を元へ戻すのは断らない）。
    """
    if stored.position_no == 0:
        return False
    trades = session.scalars(select(ClosedTrade).where(ClosedTrade.ticker == ticker)).all()
    if stored.status is InstrumentStatus.HOLDING:
        return any(trade.position_no >= stored.position_no for trade in trades)
    return any(
        trade.position_no == stored.position_no and trade.name != stored.name for trade in trades
    )


def _correct_first_change(
    session: Session, row: Instrument, entry_date: date | None, entry_micros: int | None
) -> None:
    """付け替えた保有の買った日・買値を直すとき、1 つ目の付け替えの記録の起点も合わせる。

    「買値から」と売ったときの買値は、この記録からたどる（`positions_repo.entry_value_on`）。取り消しで戻す
    起点も同じ記録なので、直さないと古い買値に戻る。付け替えの時の基準の値は、買値と同じ割合で直す。
    買値を空にしたときは記録の値を残す（後で入れ直したときに、割合を出すため。空の間は使わない）。
    `row` の値を書き換える前に呼ぶ。
    """
    change = session.scalars(
        select(SegmentChange)
        .where(SegmentChange.ticker == row.ticker, SegmentChange.position_no == row.position_no)
        .order_by(SegmentChange.changed_on, SegmentChange.id)
        .limit(1)
    ).first()
    if change is None:
        return
    change.from_entry_date = entry_date
    if entry_micros is None:
        return
    before, at_change = change.from_entry_value_micros, change.from_entry_value_at_change_micros
    if before and at_change is not None:
        at_change = int(Fraction(at_change * entry_micros, before) + Fraction(1, 2))
    else:
        at_change = None
    change.from_entry_value_micros = entry_micros
    change.from_entry_value_at_change_micros = at_change


def _normalize_note(value: str | None) -> str | None:
    """空文字・空白だけは None に正規化する（設計 2026-09-25 3-2）。

    None か strip() が空なら None、それ以外は元の値をそのまま返す
    （前後の空白を削ってしまわない）。
    """
    if value is None or not value.strip():
        return None
    return value


def _entry_columns(
    status: InstrumentStatus,
    entry_date: date | None,
    entry_price: Decimal | None,
    entry_price_source: EntryPriceSource | None,
) -> tuple[date | None, int | None, str | None]:
    # 候補は買った日・買値を持たない。渡されても保存しない
    if status is InstrumentStatus.CANDIDATE:
        return None, None, None
    if entry_price is None:
        # 買値の無い行は出どころも持たない（CHECK: 買値と出どころは両方あるか両方 NULL）
        return entry_date, None, None
    if entry_price_source is None:
        raise ValueError("買値には出どころ（entry_price_source）が要る")
    # ⚠ 有限性を先に見る。Decimal("NaN").as_tuple().exponent は int ではなく
    # "n" を返すため、桁数の判定を先に置くと TypeError で落ちて「拒否」にならない
    if not entry_price.is_finite():
        raise ValueError(f"買値が有限の数値ではありません: {entry_price}")
    # マイクロ未満は黙って切り捨てない（is_finite() 済みなので exponent は int）
    if -int(entry_price.as_tuple().exponent) > 6:
        raise ValueError(f"買値は小数第 6 位まで: {entry_price}")
    micros = int(entry_price * _MICROS)
    if micros <= 0:
        raise ValueError(f"買値は正の数: {entry_price}")
    return entry_date, micros, entry_price_source.value


def list_instruments(session: Session) -> tuple[StoredInstrument, ...]:
    """登録順（id 昇順）で全件返す。"""
    rows = session.scalars(select(Instrument).order_by(Instrument.id)).all()
    return tuple(_to_stored(row) for row in rows)


def get_instrument(session: Session, instrument_id: int) -> StoredInstrument | None:
    if instrument_id.bit_length() > 63:  # URL に打たれた、SQLite の整数に入らない番号
        return None
    row = session.get(Instrument, instrument_id)
    return _to_stored(row) if row is not None else None


def ticker_exists(
    session: Session, ticker: str, exclude_id: int | None = None
) -> bool:
    """重複チェック。編集時は自分自身を除外する（UNIQUE 制約は最後の防壁）。"""
    query = select(Instrument.id).where(Instrument.ticker == ticker)
    if exclude_id is not None:
        query = query.where(Instrument.id != exclude_id)
    return session.scalars(query).first() is not None


def create_instrument(
    session: Session,
    *,
    ticker: str,
    name: str,
    kind: SecurityKind,
    segment: Segment,
    status: InstrumentStatus,
    entry_date: date | None = None,
    entry_price: Decimal | None = None,
    entry_price_source: EntryPriceSource | None = None,
    thesis: str | None = None,
    hold_conditions: str | None = None,
    review_conditions: str | None = None,
    exit_reasons: str | None = None,
    now: datetime | None = None,
) -> int:
    entry_date_value, entry_micros, entry_source = _entry_columns(
        status, entry_date, entry_price, entry_price_source
    )
    stamp = _now_naive_utc(now)
    row = Instrument(
        ticker=ticker,
        name=name,
        kind=kind.value,
        segment=segment.value,
        status=status.value,
        position_no=(
            next_position_no(session, ticker) if status is InstrumentStatus.HOLDING else 0
        ),
        run_no=1 if status is InstrumentStatus.HOLDING else 0,
        entry_date=entry_date_value,
        entry_price_micros=entry_micros,
        entry_price_source=entry_source,
        created_at=stamp,
        updated_at=stamp,
        thesis=_normalize_note(thesis),
        hold_conditions=_normalize_note(hold_conditions),
        review_conditions=_normalize_note(review_conditions),
        exit_reasons=_normalize_note(exit_reasons),
    )
    session.add(row)
    session.commit()
    return row.id


def update_instrument(
    session: Session,
    instrument_id: int,
    *,
    ticker: str,
    name: str,
    kind: SecurityKind,
    segment: Segment,
    entry_date: date | None = None,
    entry_price: Decimal | None = None,
    entry_price_source: EntryPriceSource | None = None,
    thesis: str | None = None,
    hold_conditions: str | None = None,
    review_conditions: str | None = None,
    exit_reasons: str | None = None,
    reason: str | None = None,
    now: datetime | None = None,
) -> None:
    """status は変更しない（昇格 UI は今回作らない。仕様 8章）。

    枠が変わったら記録を積む。原本がどこにも無いので、残さなければ消える（設計書 1章）。
    保有の枠を変えないことは、呼び出し側（編集の画面）が守る。

    保有の買った日か買値が変わったら、判定の回を進める（前の起点で出した合図を引き継がない）。
    枠に入った日と基準の値（付け替えた保有）は変えない。

    4欄（thesis 等）は渡した値で常に上書きする（省略時に変更しないのではない）。
    フォームは常に4欄を送るため、空文字は `_normalize_note` が None に正規化する。
    """
    row = session.get(Instrument, instrument_id)
    if row is None:
        raise ValueError(f"instrument {instrument_id} は存在しない")
    entry_date_value, entry_micros, entry_source = _entry_columns(
        InstrumentStatus(row.status), entry_date, entry_price, entry_price_source
    )
    # 代入より前に旧値を控える。row は生きた ORM オブジェクトなので、
    # 代入した後では旧値が取れず、差分が黙って0件になる（設計書 6-1）
    before = InstrumentRuleState(segment=Segment(row.segment))
    stamp = _now_naive_utc(now)
    if (
        InstrumentStatus(row.status) is InstrumentStatus.HOLDING
        and (row.entry_date, row.entry_price_micros) != (entry_date_value, entry_micros)
    ):
        start_new_run(session, row, day=to_new_york(stamp).date(), drop_undecided=True)
        if row.segment_entry_date is not None:
            _correct_first_change(session, row, entry_date_value, entry_micros)
    if ticker != row.ticker:
        # 付け替えの記録は ticker で引く。いま持っている分だけ付いてこさせる（売り終えた分は、売った時の ticker のまま）
        session.execute(
            update(SegmentChange)
            .where(
                SegmentChange.ticker == row.ticker,
                SegmentChange.position_no.not_in(
                    select(ClosedTrade.position_no).where(ClosedTrade.ticker == row.ticker)
                ),
            )
            .values(ticker=ticker)
        )
    row.ticker = ticker
    row.name = name
    row.kind = kind.value
    row.segment = segment.value
    row.entry_date = entry_date_value
    row.entry_price_micros = entry_micros
    row.entry_price_source = entry_source
    row.thesis = _normalize_note(thesis)
    row.hold_conditions = _normalize_note(hold_conditions)
    row.review_conditions = _normalize_note(review_conditions)
    row.exit_reasons = _normalize_note(exit_reasons)
    row.updated_at = stamp
    add_rule_changes(
        session,
        instrument_rule_changes(
            before,
            InstrumentRuleState(segment=segment),
            instrument_id=row.id,
            symbol=ticker,
            reason=reason,
        ),
        occurred_at=stamp,
    )
    session.commit()


def delete_instrument(session: Session, instrument_id: int) -> None:
    row = session.get(Instrument, instrument_id)
    if row is None:
        raise ValueError(f"instrument {instrument_id} は存在しない")
    # SQLite の外部キーは有効にしていない（`PRAGMA foreign_keys` が無い）ので
    # モデルの ondelete="CASCADE" は効かない。ここで明示的に消す。
    # `instruments.id` は AUTOINCREMENT でもなく使い回されうるので、残すと
    # 同じ id で登録し直した銘柄が前の保有期間の判定履歴（最高到達段階・
    # 逆指値の前回値）を引き継いでしまう（rotation 設計 9-4）。
    session.execute(
        delete(RotationSnapshot).where(RotationSnapshot.instrument_id == instrument_id)
    )
    session.execute(
        delete(EarningsDate).where(EarningsDate.instrument_id == instrument_id)
    )
    session.execute(
        delete(DailyEvaluation).where(DailyEvaluation.instrument_id == instrument_id)
    )
    session.execute(delete(SignalEvent).where(SignalEvent.instrument_id == instrument_id))
    # 売り終えた売買の記録（closed_trades）と、その売買の付け替えは残す。売っていない保有の
    # 付け替えは消す（登録し直した銘柄が同じ番号になるため）
    session.execute(
        delete(SegmentChange).where(
            SegmentChange.ticker == row.ticker,
            SegmentChange.position_no.not_in(
                select(ClosedTrade.position_no).where(ClosedTrade.ticker == row.ticker)
            ),
        )
    )
    # 4b: AI プロンプト・回答も同じ理由で明示的に消す（4b 設計 B2 の FK は
    # SQLite 上は効かない）。回答はプロンプト経由の間接参照なので、先に
    # 回答をプロンプト id の集合で絞って消してから、プロンプト本体を消す
    prompt_ids = select(AnalysisPrompt.id).where(
        AnalysisPrompt.instrument_id == instrument_id
    )
    session.execute(delete(AnalysisAnswer).where(AnalysisAnswer.prompt_id.in_(prompt_ids)))
    session.execute(delete(Thesis).where(Thesis.instrument_id == instrument_id))
    session.execute(delete(FilingMemo).where(FilingMemo.instrument_id == instrument_id))
    session.execute(
        delete(AnalysisPrompt).where(AnalysisPrompt.instrument_id == instrument_id)
    )
    session.delete(row)
    session.commit()
