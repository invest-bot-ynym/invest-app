"""銘柄ごとの、入力してある決算日と仮説の有無（入力の画面と、詳細の「入力」の板が読む）。"""

from dataclasses import dataclass
from datetime import date

from sqlalchemy.orm import Session

from src.analysis.segments import Segment
from src.domain.types import InstrumentStatus, SecurityKind
from src.storage import theses_repo
from src.storage.earnings_dates_repo import latest_earnings_date
from src.storage.instruments_repo import StoredInstrument


@dataclass(frozen=True)
class InputFacts:
    """銘柄の行（`StoredInstrument`）に無い、入力してある物。"""

    earnings_date: date | None = None  # いちばん新しい決算日（過ぎた日のこともある）
    has_thesis: bool = False
    has_candidate_thesis: bool = False  # 今の仮説が無く、候補の時に作った仮説だけがある（保有だけ）


def asks_earnings(instrument: StoredInstrument) -> bool:
    """決算日を入力してもらう銘柄か（rotation の保有。ETF には決算が無い）。"""
    return (
        instrument.segment is Segment.ROTATION
        and instrument.status is InstrumentStatus.HOLDING
        and instrument.kind is not SecurityKind.ETF
    )


def asks_thesis(instrument: StoredInstrument) -> bool:
    """仮説を作れる銘柄か（rotation と multibagger の個別株）。"""
    return instrument.segment is not Segment.CORE and instrument.kind is not SecurityKind.ETF


def load_input_facts(session: Session, instrument: StoredInstrument) -> InputFacts:
    earnings = None
    if asks_earnings(instrument):
        earnings = latest_earnings_date(session, instrument.id)
    if not asks_thesis(instrument):
        return InputFacts(earnings)
    position = theses_repo.thesis_position(instrument)
    has_thesis = theses_repo.current_thesis(session, instrument.id, position) is not None
    has_candidate = (
        not has_thesis
        and position != 0
        and theses_repo.current_thesis(session, instrument.id, 0) is not None
    )
    return InputFacts(earnings, has_thesis, has_candidate)
