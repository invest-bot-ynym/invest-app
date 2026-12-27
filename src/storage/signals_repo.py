"""合図の判定（`daily_evaluations`）と合図の記録（`signal_events`）の読み書き（作り直し② B 部）。

どの関数も commit しない。判定の行と合図の記録は、呼び出し側の同じトランザクションで残すため。
"""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from fractions import Fraction
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from src.analysis.signals import SignalKind, SignalState
from src.storage.models import DailyEvaluation, Instrument, SignalEvent

# 比率の文字列の小数の桁（`company_materials` の材料の比率と同じ）
_RATIO_PLACES = 6


@dataclass(frozen=True)
class StoredEvaluation:
    """`daily_evaluations` の 1 行。`id` は読み出しにだけ入り、保存では使わない。"""

    instrument_id: int
    position_no: int
    run_no: int
    trade_date: date
    segment: str
    close_micros: int
    entry_value_micros: int | None
    high_micros: int | None
    high_date: date | None
    signals: Mapping[str, Any]
    rules_version: str
    settings_source: str
    materials_accepted: datetime | None
    backfilled: bool
    created_at: datetime
    id: int | None = None


@dataclass(frozen=True)
class StoredEvent:
    """`signal_events` の 1 行。`id` と `stage` は、`add_event` が返す行に入る。"""

    instrument_id: int
    position_no: int
    run_no: int
    kind: str
    occurred_on: date
    found_on: date
    evaluated_on: date
    rules_version: str
    settings: Mapping[str, Any]
    basis_key: str
    basis_accepted: datetime | None
    dividend_change: Fraction | None
    evidence: Mapping[str, Any]
    created_at: datetime
    resolved_on: date | None = None
    decision: str | None = None
    decided_at: datetime | None = None
    decision_level: Fraction | None = None
    stage: int = 1
    id: int | None = None


@dataclass(frozen=True)
class PriceDay:
    """判定の 1 行のうち、株価の列だけ。値はマイクロ単位の整数。"""

    day: date
    close: int
    entry_value: int | None
    high_date: date | None


def _dump(value: Mapping[str, Any]) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _load(text: str, where: str) -> dict[str, Any]:
    try:
        value = json.loads(text)
    except ValueError:
        raise ValueError(f"{where} の JSON が壊れている") from None
    if not isinstance(value, dict):
        raise ValueError(f"{where} の JSON が辞書でない")
    return value


_SIGNAL_STATES = frozenset(state.value for state in SignalState)
# 根拠のうち、画面が数として読む鍵と、`src/analysis/signals.py` がその値を書く形（指数・分数・NaN は書かない）
_NUMBER_KEYS = frozenset(
    "close line high entry_value level held_days limit gap share_change share_pct dps revenue_growth"
    " revenue_growth_prior baseline_revenue_growth gross_margin baseline_gross_margin".split()
)
_NUMBER = re.compile(r"-?[0-9]{1,15}(\.[0-9]{1,6})?")


def _as_written(key: str, value: object) -> bool:
    if not isinstance(value, str):
        return False
    if key == "diffs":  # 数を「,」でつないだもの。分からない回は空
        return all(not part or _NUMBER.fullmatch(part) for part in value.split(","))
    return key not in _NUMBER_KEYS or _NUMBER.fullmatch(value) is not None


def _evidence(raw: Mapping[str, Any]) -> dict[str, str]:
    """根拠の値。書いた形でないものは落とす（画面は「値が無い」として扱う）。"""
    return {key: value for key, value in raw.items() if _as_written(key, value)}


def _signals(text: str, where: str) -> dict[str, Any]:
    """合図の JSON。種別 1 つの形か値だけが壊れていれば、その種別を None にする（画面では「判定できない」になる）。"""

    def usable(raw: object) -> bool:
        if not isinstance(raw, dict):
            return False
        state, evidence = raw.get("state"), raw.get("evidence", {})
        return (
            isinstance(state, str)
            and state in _SIGNAL_STATES
            and isinstance(evidence, dict)
            and _evidence(evidence) == evidence
        )

    return {kind: raw if usable(raw) else None for kind, raw in _load(text, where).items()}


def _ratio_text(value: Fraction | None) -> str | None:
    """小数第 6 位までの文字列。半分は 0 から遠い側へ丸める。float を通さない。"""
    if value is None:
        return None
    scale = 10**_RATIO_PLACES
    scaled = abs(value) * scale
    units = (2 * scaled.numerator + scaled.denominator) // (2 * scaled.denominator)
    sign = "-" if value < 0 and units else ""  # -0.000000 は出さない
    return f"{sign}{units // scale}.{units % scale:0{_RATIO_PLACES}d}"


def _ratio(text: str | None, where: str) -> Fraction | None:
    if text is None:
        return None
    try:
        return Fraction(text)
    except (ValueError, ZeroDivisionError):
        raise ValueError(f"{where} の値が数でない") from None


def _evaluation(row: DailyEvaluation) -> StoredEvaluation:
    return StoredEvaluation(
        id=row.id,
        instrument_id=row.instrument_id,
        position_no=row.position_no,
        run_no=row.run_no,
        trade_date=row.trade_date,
        segment=row.segment,
        close_micros=row.close_micros,
        entry_value_micros=row.entry_value_micros,
        high_micros=row.high_micros,
        high_date=row.high_date,
        signals=_signals(row.signals, f"daily_evaluations の id={row.id} の signals"),
        rules_version=row.rules_version,
        settings_source=row.settings_source,
        materials_accepted=row.materials_accepted,
        backfilled=row.backfilled,
        created_at=row.created_at,
    )


def _event(row: SignalEvent) -> StoredEvent:
    where = f"signal_events の id={row.id} の"
    return StoredEvent(
        id=row.id,
        instrument_id=row.instrument_id,
        position_no=row.position_no,
        run_no=row.run_no,
        kind=row.kind,
        occurred_on=row.occurred_on,
        found_on=row.found_on,
        evaluated_on=row.evaluated_on,
        stage=row.stage,
        rules_version=row.rules_version,
        settings=_load(row.settings, f"{where} settings"),
        basis_key=row.basis_key,
        basis_accepted=row.basis_accepted,
        dividend_change=_ratio(row.dividend_change, f"{where} dividend_change"),
        evidence=_evidence(_load(row.evidence, f"{where} evidence")),
        resolved_on=row.resolved_on,
        decision=row.decision,
        decided_at=row.decided_at,
        decision_level=_ratio(row.decision_level, f"{where} decision_level"),
        created_at=row.created_at,
    )


def latest_evaluation(session: Session, instrument_id: int, run_no: int) -> StoredEvaluation | None:
    """その回の、取引日がいちばん新しい判定。"""
    row = session.scalars(
        select(DailyEvaluation)
        .where(DailyEvaluation.instrument_id == instrument_id, DailyEvaluation.run_no == run_no)
        .order_by(DailyEvaluation.trade_date.desc())
        .limit(1)
    ).first()
    return None if row is None else _evaluation(row)


def evaluation_on_or_before(
    session: Session, instrument_id: int, run_no: int, day: date
) -> StoredEvaluation | None:
    """その回の、`day` 以前でいちばん新しい判定。"""
    row = session.scalars(
        select(DailyEvaluation)
        .where(
            DailyEvaluation.instrument_id == instrument_id,
            DailyEvaluation.run_no == run_no,
            DailyEvaluation.trade_date <= day,
        )
        .order_by(DailyEvaluation.trade_date.desc())
        .limit(1)
    ).first()
    return None if row is None else _evaluation(row)


def price_days(session: Session, instrument_id: int, run_no: int) -> tuple[PriceDay, ...]:
    """その回の全部の行の株価。新しい順。合図の JSON は読まない。"""
    rows = session.execute(
        select(
            DailyEvaluation.trade_date,
            DailyEvaluation.close_micros,
            DailyEvaluation.entry_value_micros,
            DailyEvaluation.high_date,
        )
        .where(DailyEvaluation.instrument_id == instrument_id, DailyEvaluation.run_no == run_no)
        .order_by(DailyEvaluation.trade_date.desc())
    )
    return tuple(PriceDay(*row) for row in rows)


def save_evaluation(session: Session, row: StoredEvaluation) -> None:
    """判定を 1 行保存する。同じ `(instrument_id, run_no, trade_date)` の行は中身を置き換える。"""
    target = session.scalars(
        select(DailyEvaluation).where(
            DailyEvaluation.instrument_id == row.instrument_id,
            DailyEvaluation.run_no == row.run_no,
            DailyEvaluation.trade_date == row.trade_date,
        )
    ).first()
    if target is None:
        target = DailyEvaluation(
            instrument_id=row.instrument_id, run_no=row.run_no, trade_date=row.trade_date
        )
        session.add(target)
    target.position_no = row.position_no
    target.segment = row.segment
    target.close_micros = row.close_micros
    target.entry_value_micros = row.entry_value_micros
    target.high_micros = row.high_micros
    target.high_date = row.high_date
    target.signals = _dump(row.signals)
    target.rules_version = row.rules_version
    target.settings_source = row.settings_source
    target.materials_accepted = row.materials_accepted
    target.backfilled = row.backfilled
    target.created_at = row.created_at


def events_for(session: Session, instrument_id: int) -> tuple[StoredEvent, ...]:
    """その銘柄の合図の記録（全部の回）。新しい順。"""
    rows = session.scalars(
        select(SignalEvent)
        .where(SignalEvent.instrument_id == instrument_id)
        .order_by(
            SignalEvent.occurred_on.desc(),
            SignalEvent.run_no.desc(),
            SignalEvent.stage.desc(),
            SignalEvent.id.desc(),
        )
    )
    return tuple(_event(row) for row in rows)


def last_event(
    session: Session, instrument_id: int, run_no: int, kind: SignalKind
) -> StoredEvent | None:
    """その回・その種別で、いちばん新しい合図。"""
    row = session.scalars(
        select(SignalEvent)
        .where(
            SignalEvent.instrument_id == instrument_id,
            SignalEvent.run_no == run_no,
            SignalEvent.kind == kind.value,
        )
        .order_by(SignalEvent.occurred_on.desc(), SignalEvent.stage.desc())
        .limit(1)
    ).first()
    return None if row is None else _event(row)


def add_event(session: Session, row: StoredEvent) -> StoredEvent:
    """合図を 1 件足す。`stage` は同じ日の同じ種別の最大 + 1 を入れる（`row` の値は使わない）。"""
    last_stage = session.scalar(
        select(func.max(SignalEvent.stage)).where(
            SignalEvent.instrument_id == row.instrument_id,
            SignalEvent.run_no == row.run_no,
            SignalEvent.kind == row.kind,
            SignalEvent.occurred_on == row.occurred_on,
        )
    )
    target = SignalEvent(
        instrument_id=row.instrument_id,
        position_no=row.position_no,
        run_no=row.run_no,
        kind=str(row.kind),
        occurred_on=row.occurred_on,
        found_on=row.found_on,
        evaluated_on=row.evaluated_on,
        stage=(last_stage or 0) + 1,
        rules_version=row.rules_version,
        settings=_dump(row.settings),
        basis_key=row.basis_key,
        basis_accepted=row.basis_accepted,
        dividend_change=_ratio_text(row.dividend_change),
        evidence=_dump(row.evidence),
        resolved_on=row.resolved_on,
        decision=row.decision,
        decided_at=row.decided_at,
        decision_level=_ratio_text(row.decision_level),
        created_at=row.created_at,
    )
    session.add(target)
    session.flush()
    return _event(target)


def _event_row(session: Session, event_id: int) -> SignalEvent:
    row = session.get(SignalEvent, event_id)
    if row is None:
        raise ValueError(f"signal_events の id={event_id} の行が無い")
    return row


def resolve_event(session: Session, event_id: int, day: date) -> None:
    """合図の続きが終わった日を入れる。もう入っていれば変えない。"""
    row = _event_row(session, event_id)
    if row.resolved_on is None:
        row.resolved_on = day


def set_decision(
    session: Session,
    event_id: int,
    decision: str | None,
    *,
    decided_at: datetime | None,
    level: Fraction | None,
) -> None:
    """合図への判断を入れる（入れ直せる）。`decision` が None なら 3 列とも消す。"""
    row = _event_row(session, event_id)
    row.decision = decision
    row.decided_at = None if decision is None else decided_at
    row.decision_level = None if decision is None else _ratio_text(level)


def delete_undecided_events_on(session: Session, instrument_id: int, run_no: int, day: date) -> int:
    """`day` の判定の行で記録した、判断の無い合図を消して、消した数を返す（最新の日の判定し直し用）。"""
    rows = session.scalars(
        select(SignalEvent).where(
            SignalEvent.instrument_id == instrument_id,
            SignalEvent.run_no == run_no,
            SignalEvent.evaluated_on == day,
            SignalEvent.decision.is_(None),
        )
    ).all()
    for row in rows:
        session.delete(row)
    session.flush()
    return len(rows)


def reopen_events_resolved_on(session: Session, instrument_id: int, run_no: int, day: date) -> int:
    """`day` に終わらせた合図を続いている状態に戻して、戻した数を返す（最新の日の判定し直し用）。"""
    rows = session.scalars(
        select(SignalEvent).where(
            SignalEvent.instrument_id == instrument_id,
            SignalEvent.run_no == run_no,
            SignalEvent.resolved_on == day,
        )
    ).all()
    for row in rows:
        row.resolved_on = None
    session.flush()
    return len(rows)


def carried_decision(
    session: Session,
    instrument_id: int,
    *,
    position_no: int,
    run_no: int,
    kind: SignalKind,
    occurred_on: date,
) -> StoredEvent | None:
    """前の回の、種別と発生日が同じで判断のある合図（判断 14。いくつもあれば回がいちばん新しいもの）。"""
    row = session.scalars(
        select(SignalEvent)
        .where(
            SignalEvent.instrument_id == instrument_id,
            SignalEvent.position_no == position_no,
            SignalEvent.run_no < run_no,
            SignalEvent.kind == kind.value,
            SignalEvent.occurred_on == occurred_on,
            SignalEvent.decision.is_not(None),
        )
        .order_by(SignalEvent.run_no.desc(), SignalEvent.stage.desc())
        .limit(1)
    ).first()
    return None if row is None else _event(row)


def start_new_run(
    session: Session, instrument: Instrument, *, day: date, drop_undecided: bool
) -> int:
    """今の判定の回を閉じて、次の回の番号を返す。

    続いている合図には `day` を入れる。`drop_undecided`（買った日や買値の訂正）のときは、
    今の回の判断の無い合図を消す。
    """
    session.execute(
        update(SignalEvent)
        .where(
            SignalEvent.instrument_id == instrument.id,
            SignalEvent.run_no == instrument.run_no,
            SignalEvent.resolved_on.is_(None),
        )
        .values(resolved_on=day)
    )
    if drop_undecided:
        session.execute(
            delete(SignalEvent).where(
                SignalEvent.instrument_id == instrument.id,
                SignalEvent.run_no == instrument.run_no,
                SignalEvent.decision.is_(None),
            )
        )
    instrument.run_no += 1
    return instrument.run_no
