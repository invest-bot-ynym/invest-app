"""multibagger の仮説の読み書き（作り直し③ 設計 11-2・14 章）。

閉じていない行が今の仮説で、(銘柄, position_no) ごとに 1 行。持っていない銘柄の position_no は 0。
`adopt` は commit する。ほかの書き込みは commit しない（`positions_repo` の 1 つの書き込みの中で呼ぶ）。
保存した JSON が壊れた行は、読むときには無いものとして扱う。
"""

import json
from dataclasses import asdict, dataclass, fields
from datetime import UTC, date, datetime
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.ai.services import AI_SERVICES
from src.analysis.signals import SignalKind
from src.analysis.thesis_checks import (
    TYPE_VERSION,
    ThesisNumbers,
    ThesisType,
    numbers_from_json,
    numbers_to_json,
    type_from_json,
    type_to_json,
)
from src.domain.thesis import WHAT_GROWS_MAX, ThesisDraft
from src.domain.types import InstrumentStatus, SecurityKind
from src.market.us_market_time import to_new_york
from src.storage import signals_repo
from src.storage.instruments_repo import StoredInstrument
from src.storage.models import Thesis

_SOURCES = frozenset(service.key for service in AI_SERVICES)
_SIGNAL_KINDS = frozenset({SignalKind.THESIS_BROKEN.value, SignalKind.THESIS_STALLED.value})
_DRAFT_KEYS = frozenset(item.name for item in fields(ThesisDraft))


class CloseReason(StrEnum):
    REPLACED = "replaced"  # 作り直した
    SOLD = "sold"  # 全部売った
    CARRIED = "carried"  # 候補の時の仮説を保有へ写した


@dataclass(frozen=True)
class NewThesis:
    what_grows: str
    source: str  # 下書きを作った社の鍵
    source_prompt_id: int | None
    draft: ThesisDraft
    raw_text: str
    baseline: ThesisNumbers
    basis_accn: str | None
    basis_period_end: date
    values: ThesisType


@dataclass(frozen=True)
class StoredThesis(NewThesis):
    id: int
    instrument_id: int
    position_no: int
    baseline_as_of: datetime
    adopted_at: datetime
    closed_at: datetime | None
    closed_reason: CloseReason | None


def _naive_utc(now: datetime) -> datetime:
    return now if now.tzinfo is None else now.astimezone(UTC).replace(tzinfo=None)


def _draft_from_json(text: str) -> tuple[ThesisDraft, str]:
    try:
        payload = json.loads(text)
    except RecursionError as error:
        raise ValueError("JSON の入れ子が深すぎる") from error
    if not isinstance(payload, dict):
        raise ValueError("下書きの形が違う")
    draft, raw_text = payload.get("draft"), payload.get("raw_text")
    if (
        not isinstance(draft, dict)
        or draft.keys() != _DRAFT_KEYS
        or not all(isinstance(value, str) for value in draft.values())
        or not isinstance(raw_text, str)
    ):
        raise ValueError("下書きの形が違う")
    return ThesisDraft(**draft), raw_text


def _baseline_json(numbers: ThesisNumbers, basis_accn: str | None) -> str:
    """基準の値と、基準の提出の番号（列が無いので同じ JSON に持つ。`numbers_from_json` は余分な鍵を読まない）。"""
    return json.dumps({**json.loads(numbers_to_json(numbers)), "basis_accn": basis_accn})


def _baseline_from_json(text: str) -> tuple[ThesisNumbers, str | None]:
    numbers = numbers_from_json(text)  # 形が違えば ValueError。通れば JSON の object
    basis_accn = json.loads(text).get("basis_accn")
    if basis_accn is not None and not isinstance(basis_accn, str):
        raise ValueError("基準の提出の番号の形が違う")
    return numbers, basis_accn


def _read(row: Thesis) -> StoredThesis | None:
    """壊れた行は None（例外を画面へ漏らさない）。"""
    try:
        draft, raw_text = _draft_from_json(row.draft_json)
        baseline, basis_accn = _baseline_from_json(row.baseline_json)
        values = type_from_json(row.type_values_json)
    except ValueError:
        return None
    return StoredThesis(
        what_grows=row.what_grows,
        source=row.source,
        source_prompt_id=row.source_prompt_id,
        draft=draft,
        raw_text=raw_text,
        baseline=baseline,
        basis_accn=basis_accn,
        basis_period_end=row.basis_period_end,
        values=values,
        id=row.id,
        instrument_id=row.instrument_id,
        position_no=row.position_no,
        baseline_as_of=row.baseline_as_of,
        adopted_at=row.adopted_at,
        closed_at=row.closed_at,
        closed_reason=None if row.closed_reason is None else CloseReason(row.closed_reason),
    )


def _open_row(session: Session, instrument_id: int, position_no: int) -> Thesis | None:
    return session.scalars(
        select(Thesis).where(
            Thesis.instrument_id == instrument_id,
            Thesis.position_no == position_no,
            Thesis.closed_at.is_(None),
        )
    ).first()


def _close(row: Thesis, reason: CloseReason, stamp: datetime) -> None:
    row.closed_at = stamp
    row.closed_reason = reason.value


def thesis_position(instrument: StoredInstrument) -> int:
    """仮説を結ぶ番号。保有なら今の売買の番号、候補なら 0。"""
    return instrument.position_no if instrument.status is InstrumentStatus.HOLDING else 0


def current_thesis(session: Session, instrument_id: int, position_no: int) -> StoredThesis | None:
    row = _open_row(session, instrument_id, position_no)
    return None if row is None else _read(row)


def closed_theses(session: Session, instrument_id: int) -> tuple[StoredThesis, ...]:
    """閉じた仮説（新しい順）。"""
    rows = session.scalars(
        select(Thesis)
        .where(Thesis.instrument_id == instrument_id, Thesis.closed_at.is_not(None))
        .order_by(Thesis.closed_at.desc(), Thesis.id.desc())
    )
    return tuple(stored for row in rows if (stored := _read(row)) is not None)


def adopt(
    session: Session, instrument: StoredInstrument, new: NewThesis, *, now: datetime
) -> None:
    """下書きを 1 つ採る。同じ組の今の仮説は閉じ、保有なら続いている仮説の合図も閉じる。"""
    what_grows = new.what_grows.strip()
    if instrument.kind is SecurityKind.ETF:
        raise ValueError("ETF には仮説を作れません")
    if not 1 <= len(what_grows) <= WHAT_GROWS_MAX:
        raise ValueError(f"「何が伸びるか」は 1〜{WHAT_GROWS_MAX} 字にしてください")
    if new.source not in _SOURCES:
        raise ValueError("下書きを作った社が分かりません")
    stamp = _naive_utc(now)
    position_no = thesis_position(instrument)
    previous = _open_row(session, instrument.id, position_no)
    if previous is not None:
        _close(previous, CloseReason.REPLACED, stamp)
        session.flush()  # 今の仮説の一意の索引があるので、新しい行より先に閉じる
    if instrument.status is InstrumentStatus.HOLDING:
        day = to_new_york(stamp).date()
        for event in signals_repo.events_for(session, instrument.id):
            if (
                event.run_no == instrument.run_no
                and event.resolved_on is None
                and event.kind in _SIGNAL_KINDS
            ):
                assert event.id is not None  # DB から読んだ行
                signals_repo.resolve_event(session, event.id, day)
    session.add(
        Thesis(
            instrument_id=instrument.id,
            symbol=instrument.ticker,
            position_no=position_no,
            what_grows=what_grows,
            source=new.source,
            source_prompt_id=new.source_prompt_id,
            draft_json=json.dumps(
                {"draft": asdict(new.draft), "raw_text": new.raw_text}, ensure_ascii=False
            ),
            baseline_json=_baseline_json(new.baseline, new.basis_accn),
            basis_period_end=new.basis_period_end,
            baseline_as_of=stamp,
            type_version=TYPE_VERSION,
            type_values_json=type_to_json(new.values),
            adopted_at=stamp,
        )
    )
    session.commit()


def carry(session: Session, instrument_id: int, *, to_position: int, stamp: datetime) -> bool:
    """候補の時の仮説を保有の番号へ写し、元の行を閉じる。写せなければ False。

    基準・型・採った日はそのまま持つ（新しい日にしない）。
    """
    source = _open_row(session, instrument_id, 0)
    if source is None or _read(source) is None:
        return False
    if _open_row(session, instrument_id, to_position) is not None:
        return False
    session.add(
        Thesis(
            instrument_id=source.instrument_id,
            symbol=source.symbol,
            position_no=to_position,
            what_grows=source.what_grows,
            source=source.source,
            source_prompt_id=source.source_prompt_id,
            draft_json=source.draft_json,
            baseline_json=source.baseline_json,
            basis_period_end=source.basis_period_end,
            baseline_as_of=source.baseline_as_of,
            type_version=source.type_version,
            type_values_json=source.type_values_json,
            adopted_at=source.adopted_at,
        )
    )
    _close(source, CloseReason.CARRIED, stamp)
    return True


def close_all(
    session: Session, instrument_id: int, *, reason: CloseReason, stamp: datetime
) -> None:
    """その銘柄の閉じていない仮説（保有の番号の分と 0 の分）を全部閉じる。"""
    for row in session.scalars(
        select(Thesis).where(Thesis.instrument_id == instrument_id, Thesis.closed_at.is_(None))
    ):
        _close(row, reason, stamp)


def reopen_sold(session: Session, instrument_id: int, *, closed_at: datetime) -> None:
    """その売却で閉じた仮説を開き直す。同じ番号に今の仮説があれば、その行は開かない。"""
    rows = session.scalars(
        select(Thesis)
        .where(
            Thesis.instrument_id == instrument_id,
            Thesis.closed_reason == CloseReason.SOLD.value,
            Thesis.closed_at == closed_at,
        )
        .order_by(Thesis.id.desc())
    ).all()
    for row in rows:
        if _open_row(session, instrument_id, row.position_no) is None:
            row.closed_at = None
            row.closed_reason = None
            session.flush()
