"""保存した判定の、新しい 2 行（今と、1 つ前の取引日）。前回比（ホームと銘柄の詳細）が読む。"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from fractions import Fraction

from sqlalchemy.orm import Session

from src.domain.types import Holding
from src.storage import positions_repo, signals_repo
from src.storage.instruments_repo import StoredInstrument, get_instrument
from src.storage.signals_repo import StoredEvaluation


@dataclass(frozen=True)
class JudgedRows:
    """`entry_micros` は、その行の日の株数にそろえた買値（マイクロ単位）。"""

    row: StoredEvaluation | None
    previous: StoredEvaluation | None
    entry_micros: Fraction | None = None
    previous_entry_micros: Fraction | None = None


def load_judged_rows(session: Session, instrument: StoredInstrument) -> JudgedRows:
    row = signals_repo.latest_evaluation(session, instrument.id, instrument.run_no)
    if row is None:
        return JudgedRows(None, None)
    entry = positions_repo.entry_value_on(session, instrument, row)
    previous = signals_repo.evaluation_on_or_before(
        session, instrument.id, instrument.run_no, row.trade_date - timedelta(days=1)
    )
    if previous is None:
        return JudgedRows(row, None, entry)
    return JudgedRows(
        row, previous, entry, positions_repo.entry_value_on(session, instrument, previous)
    )


def load_all_judged_rows(
    session: Session, holdings: Sequence[Holding]
) -> tuple[tuple[Holding, JudgedRows], ...]:
    """保有の全部。登録の行が無い保有（見本の表示）は飛ばす。"""
    found = []
    for holding in holdings:
        if holding.instrument_id is None:
            continue
        instrument = get_instrument(session, holding.instrument_id)
        if instrument is not None:
            found.append((holding, load_judged_rows(session, instrument)))
    return tuple(found)
