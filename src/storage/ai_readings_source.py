"""「AI 解説」の節のデータ（作り直し③ 設計 8-2・12 章）。

どの画面も、その画面の種類の、回答がある最新の本文だけを使う。
- 持っている銘柄の詳細: 今の保有の本文（前の保有の分・候補の時の分・比べ・仮説・前の形は出さない）
- 持っていない候補の画面: 候補の材料の本文
- 比べの画面: その 2 銘柄の比べの本文
ほかの分は記録の画面で読む。
"""

from sqlalchemy.orm import Session

from src.domain.types import InstrumentStatus
from src.storage.analysis_repo import (
    KIND_CANDIDATE,
    KIND_COMPARE,
    KIND_HOLDING,
    answers_for,
    has_old_answers,
    latest_answered,
    previous_comparable,
)
from src.storage.history_source import readings_by_service
from src.storage.instruments_repo import StoredInstrument
from src.view.ai_readings import AiReadingsView, build_ai_readings
from src.view.prompt_page import prompt_path


def _load(
    session: Session,
    instrument: StoredInstrument,
    *,
    kind: str,
    position_no: int,
    prompt_href: str | None,
    counter_symbol: str | None = None,
    has_old: bool = False,
) -> AiReadingsView:
    prompt = latest_answered(
        session,
        instrument_id=instrument.id,
        kind=kind,
        position_no=position_no,
        counter_symbol=counter_symbol,
    )
    if prompt is None:
        return build_ai_readings(None, (), previous=None, prompt_href=prompt_href, has_old=has_old)
    earlier = previous_comparable(session, prompt)
    previous = None if earlier is None else readings_by_service(answers_for(session, earlier.id))
    return build_ai_readings(
        prompt, answers_for(session, prompt.id), previous=previous, prompt_href=prompt_href
    )


def load_ai_readings(
    session: Session, instrument: StoredInstrument, *, is_etf: bool
) -> AiReadingsView:
    """登録してある銘柄の読み。持っていれば今の保有の分、持っていなければ候補の材料の分。"""
    if is_etf:
        return build_ai_readings(None, (), previous=None, prompt_href=None, is_etf=True)
    holding = instrument.status is InstrumentStatus.HOLDING
    kind = KIND_HOLDING if holding else KIND_CANDIDATE
    return _load(
        session,
        instrument,
        kind=kind,
        position_no=instrument.position_no if holding else 0,
        prompt_href=prompt_path(instrument.ticker, kind),
        has_old=has_old_answers(session, instrument.id),
    )


def load_compare_readings(
    session: Session, held: StoredInstrument, other: str
) -> AiReadingsView:
    """今の保有（A）と `other`（B）の比べの読み。"""
    return _load(
        session,
        held,
        kind=KIND_COMPARE,
        position_no=held.position_no,
        prompt_href=prompt_path(held.ticker, KIND_COMPARE, other),
        counter_symbol=other,
    )
