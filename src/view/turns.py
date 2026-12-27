"""前回比: 前の判定と今の判定を、同じ形で横に並べるための値（銘柄の詳細とホーム）。

どちらの側も、保存した判定の行（`daily_evaluations`）だけから決める。画面で計算し直すのは、買値比だけ。
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from fractions import Fraction

from src.analysis.segments import Segment
from src.analysis.signals import THESIS_MARK, SignalKind
from src.domain.gauge import Cell, row_cells
from src.domain.labels import SIGNAL_KIND_LABEL
from src.domain.signal_board import THESIS_KINDS
from src.storage.signals_repo import StoredEvaluation
from src.view import format as fmt


@dataclass(frozen=True)
class TurnSideView:
    """前か今の 1 つの側。`pct_text` は買値比（出せなければ「データ不足」）。"""

    day_text: str
    cells: tuple[Cell, ...]
    pct_text: str
    symbol: str
    word: str


@dataclass(frozen=True)
class TurnView:
    was: TurnSideView
    now: TurnSideView


def evidence_of(row: StoredEvaluation | None, kind: SignalKind) -> Mapping[str, str]:
    signal = None if row is None else row.signals.get(kind.value)
    return signal.get("evidence", {}) if isinstance(signal, dict) else {}


def row_states(row: StoredEvaluation) -> dict[SignalKind, str]:
    """行に保存した種別ごとの状態。決算を待っている仮説の合図は waiting（保存した状態は unknown）。"""
    return {
        kind: "waiting" if "waiting" in signal.get("evidence", {}) else str(signal["state"])
        for kind in SignalKind
        if isinstance(signal := row.signals.get(kind.value), dict)
    }


def state_pairs(
    row: StoredEvaluation, previous: StoredEvaluation
) -> tuple[tuple[SignalKind, str, str], ...]:
    """比べられる種別の（種別, 前の状態, 今の状態）。仮説が違う判定（作り直した・新しく採った）は比べない。"""
    before = row_states(previous)
    return tuple(
        (kind, before[kind], state)
        for kind, state in row_states(row).items()
        if kind in before
        and (
            kind not in THESIS_KINDS
            or evidence_of(row, kind).get(THESIS_MARK)
            == evidence_of(previous, kind).get(THESIS_MARK)
        )
    )


def _word(row: StoredEvaluation) -> tuple[str, str]:
    """その行の状態の記号と語。"""
    states = row_states(row)
    fired = [SIGNAL_KIND_LABEL[kind] for kind, state in states.items() if state == "fired"]
    if len(fired) == 1:
        return "!", f"{fired[0]} 合図あり"
    if fired:
        return "!", f"合図 {len(fired)} つ"
    if "unknown" in states.values() or None in row.signals.values():  # None は、保存した形が壊れていた種別
        return "?", "判定待ち"
    return "", "合図なし"


def _pct_text(row: StoredEvaluation, entry_micros: Fraction | None) -> str:
    if entry_micros is None or entry_micros <= 0 or row.close_micros <= 0:
        return "データ不足"
    ratio = (Fraction(row.close_micros) / entry_micros - 1) * 100
    return fmt.signed_percent(Decimal(ratio.numerator) / Decimal(ratio.denominator))


def _side(
    row: StoredEvaluation, segment: Segment, entry_micros: Fraction | None, today: date
) -> TurnSideView:
    symbol, word = _word(row)
    return TurnSideView(
        day_text=fmt.day_label(row.trade_date, today=today),
        cells=row_cells(row, segment),
        pct_text=_pct_text(row, entry_micros),
        symbol=symbol,
        word=word,
    )


def build_turn(
    row: StoredEvaluation,
    previous: StoredEvaluation,
    segment: Segment,
    *,
    entry_micros: Fraction | None,
    previous_entry_micros: Fraction | None,
    today: date,
) -> TurnView:
    """`entry_micros` は、その行の日の株数にそろえた買値（マイクロ単位）。"""
    return TurnView(
        was=_side(previous, segment, previous_entry_micros, today),
        now=_side(row, segment, entry_micros, today),
    )
