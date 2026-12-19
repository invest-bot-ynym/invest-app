"""instruments ＋ app_settings から画面1枚分の PortfolioSnapshot を組み立てる。

市場データ（株価・配当・分析）は Phase 3 の範囲。ここでは一切埋めず、
dataclass の既定値（None）のままにする → 画面側が「? データ不足」に落とす。
Phase 3 で市場データが入るときは、この関数を拡張して渡す（接続点はここ1箇所）。
"""

from decimal import Decimal

from sqlalchemy.orm import Session

from src.domain.clock import today_jst
from src.domain.entry import MICROS_PER_DOLLAR
from src.domain.labels import chip_label
from src.domain.types import (
    Candidate,
    Holding,
    InstrumentStatus,
    PortfolioSnapshot,
    ThesisNotes,
)
from src.storage.instruments_repo import StoredInstrument, list_instruments
from src.storage.settings_repo import load_settings


def _thesis_notes(stored: StoredInstrument) -> ThesisNotes | None:
    """4欄すべて None なら None（domain は storage に依存しないので、
    StoredInstrument からの変換はここで行う）。"""
    notes = ThesisNotes(
        thesis=stored.thesis,
        hold_conditions=stored.hold_conditions,
        review_conditions=stored.review_conditions,
        exit_reasons=stored.exit_reasons,
    )
    return None if notes.is_empty else notes


def to_holding(stored: StoredInstrument) -> Holding:
    return Holding(
        ticker=stored.ticker,
        name=stored.name,
        classification=stored.classification,
        kind=stored.kind,
        category_label=chip_label(stored.classification, stored.strategy),
        strategy=stored.strategy,
        entry_date=stored.entry_date,
        entry_price=(
            Decimal(stored.entry_price_micros) / MICROS_PER_DOLLAR
            if stored.entry_price_micros is not None
            else None
        ),
        entry_price_source=stored.entry_price_source,
        thesis_notes=_thesis_notes(stored),
    )


def _to_candidate(stored: StoredInstrument) -> Candidate:
    # 「（想定）」は付けない（view/holdings.py が表示時に付ける。二重になる）
    return Candidate(
        ticker=stored.ticker,
        name=stored.name,
        kind=stored.kind,
        planned_classification=stored.classification,
        category_label=chip_label(stored.classification, stored.strategy),
        planned_strategy=stored.strategy,
        thesis_notes=_thesis_notes(stored),
    )


def build_portfolio_snapshot(session: Session) -> PortfolioSnapshot:
    holdings: list[Holding] = []
    candidates: list[Candidate] = []
    for stored in list_instruments(session):
        if stored.status is InstrumentStatus.HOLDING:
            holdings.append(to_holding(stored))
        else:
            candidates.append(_to_candidate(stored))
    return PortfolioSnapshot(
        holdings=tuple(holdings),
        candidates=tuple(candidates),
        settings=load_settings(session),
        is_sample=False,
        today=today_jst(),
    )
