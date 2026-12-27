"""ゲージの種類・状態・区画の数（作り直し④ A 部）。

読み方は `docs/design/2026-12-25-p4-app.md` の 1・2 節。画面はここで決めた値を出すだけ。
数は Decimal と Fraction（float を通さない）。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from fractions import Fraction
from typing import TYPE_CHECKING

from src.analysis.segments import Segment
from src.analysis.signals import SELL_KINDS, SignalKind
from src.domain.entry import holding_pct_from_entry
from src.domain.overall_status import OverallState, overall_state
from src.domain.signal_board import (
    OPEN_STATES,
    HoldingSignals,
    ShownState,
    actions_for,
    is_quiet_thesis,
)
from src.domain.types import Holding, SecurityKind, Settings
from src.view.signal_text import basis_name

if TYPE_CHECKING:
    from src.storage.signals_repo import PriceDay, StoredEvaluation


class GaugeKind(StrEnum):
    MARGIN = "margin"  # 線までの余裕（乗換・育成）
    RULES = "rules"  # 決まりの区画（core）


class GaugeState(StrEnum):
    SELL = "sell"
    REVIEW = "review"
    PENDING = "pending"
    UNKNOWN = "unknown"
    NONE = "none"


class Cell(StrEnum):
    CLEAR = "clear"
    HIT = "hit"
    WAIT = "wait"
    OFF = "off"  # 確認して持ち続けると決めた合図


@dataclass(frozen=True)
class Edge:
    name: str
    value: Decimal


@dataclass(frozen=True)
class Gauge:
    kind: GaugeKind
    state: GaugeState
    lit: int | None  # margin の光る区画（0〜10）。出せないときは None（0 とは別）
    cells: tuple[Cell, ...]
    cell_names: tuple[str, ...]
    over: bool
    line: Edge | None  # 左の端（ここまで下がったら合図）
    base: Edge | None  # 右の端（買値か高値）
    close: Decimal | None = None  # 今の値段。線と基準があるときだけ

    @property
    def at(self) -> int | None:
        """今の値段が、線（0）から基準（100）までのどこか。端より外は端に止める。"""
        if self.close is None or self.line is None or self.base is None:
            return None
        width = self.base.value - self.line.value
        if width <= 0:
            return None
        return max(0, min(100, round((self.close - self.line.value) * 100 / width)))


_STATE = {
    OverallState.SELL: GaugeState.SELL,
    OverallState.SELL_PENDING: GaugeState.PENDING,
    OverallState.SELL_UNKNOWN: GaugeState.UNKNOWN,
    OverallState.REVIEW: GaugeState.REVIEW,
    OverallState.PENDING: GaugeState.PENDING,
    OverallState.UNKNOWN: GaugeState.UNKNOWN,
    OverallState.CONFIRMED: GaugeState.NONE,
    OverallState.NONE: GaugeState.NONE,
    OverallState.NO_DATA: GaugeState.PENDING,
}
_CELLS = 10
_MARGIN_KINDS = {
    Segment.ROTATION: (SignalKind.STOP, SignalKind.TRAIL),  # 同じ値なら先の STOP
    Segment.MULTIBAGGER: (SignalKind.DRAWDOWN,),
}
_LINE_NAME = {
    SignalKind.STOP: "損切り線",
    SignalKind.TRAIL: "利益保護線",
    SignalKind.DRAWDOWN: "急落線",
}
_JUDGED = (ShownState.FIRED, ShownState.CLEAR)


def lit_cells(close: Decimal, line: Decimal, base: Decimal) -> int | None:
    """線から基準までを 10 に分けた、光る区画の数。基準が線以下なら None。

    終値が線以下なら 0、線より上なら 1 以上（切り捨て）。
    """
    if base <= line:
        return None
    if close <= line:
        return 0
    if close >= base:
        return _CELLS
    return max(1, int((close - line) * _CELLS // (base - line)))


def _number(text: str | None) -> Decimal | None:
    """根拠の文字列。数でない・有限でないものは無いのと同じ。"""
    if text is None:
        return None
    try:
        value = Decimal(text)
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def _edges(
    evidences: Mapping[SignalKind, Mapping[str, str]], segment: Segment, *, rebased: bool
) -> tuple[Edge | None, Edge | None]:
    """合図の線と基準。線が 2 本なら値の高いほう。1 本でも出せなければ、どちらも無し。

    `evidences` は、判定できた種別の根拠だけを持つ。
    """
    found = []
    for kind in _MARGIN_KINDS[segment]:
        evidence = evidences.get(kind, {})
        value = _number(evidence.get("line"))
        if value is None:
            return None, None
        found.append((value, kind, evidence))
    value, kind, evidence = max(found, key=lambda item: item[0])
    line = Edge(_LINE_NAME[kind], value)
    if kind is SignalKind.STOP:
        base_key, base_name = "entry_value", basis_name(rebased)
    else:
        base_key, base_name = "high", "高値"
    base = _number(evidence.get(base_key))
    return line, None if base is None else Edge(base_name, base)


def _signal_edges(signals: HoldingSignals, segment: Segment) -> tuple[Edge | None, Edge | None]:
    judged = {
        kind: shown.evidence for kind, shown in signals.states.items() if shown.state in _JUDGED
    }
    return _edges(judged, segment, rebased=signals.rebased)


def margin_cells(lit: int | None, state: GaugeState) -> tuple[Cell, ...]:
    """余裕の区画を、小さな列にしたもの。主役のゲージ（web/scene/gauge_kit.js）と同じ決まりで割る。

    売りは全部ひび、見直しは光る端の 1 つだけひび、出せないときは曇る。確認済みで余裕が 0 なら全部消える。
    """
    if state is GaugeState.SELL:
        return (Cell.HIT,) * _CELLS
    if lit is None:
        cells = [Cell.WAIT] * _CELLS
    else:
        cells = [Cell.CLEAR] * lit + [Cell.OFF] * (_CELLS - lit)
    if state is GaugeState.REVIEW:
        cells[max(0, (lit or 0) - 1)] = Cell.HIT
    return tuple(cells)


def strip_cells(gauge: Gauge) -> tuple[Cell, ...]:
    """銘柄の行に付ける、小さな区画の列。主役のゲージと同じ見え方。"""
    if gauge.kind is GaugeKind.RULES:
        return gauge.cells
    return margin_cells(gauge.lit, gauge.state)


def row_cells(row: StoredEvaluation, segment: Segment) -> tuple[Cell, ...]:
    """保存した判定の 1 行からの、小さな区画の列（前の判定と今の判定の比べに使う）。"""
    signals = {
        kind: found for kind in SignalKind if isinstance(found := row.signals.get(kind.value), dict)
    }
    if segment is Segment.CORE:
        if SignalKind.DIVIDEND_CUT.value not in row.signals:
            return (Cell.CLEAR,)  # 減配の種別が無い行は ETF（合図の決まりを当てない）
        cut = signals.get(SignalKind.DIVIDEND_CUT, {"state": None})
        return ({"fired": Cell.HIT, "clear": Cell.CLEAR}.get(str(cut["state"]), Cell.WAIT),)
    judged = {
        kind: found.get("evidence", {})
        for kind, found in signals.items()
        if found["state"] in ("fired", "clear")
    }
    fired = {kind for kind, found in signals.items() if found["state"] == "fired"}
    state = GaugeState.NONE
    if fired:
        state = GaugeState.SELL if fired & SELL_KINDS else GaugeState.REVIEW
    line, base = _edges(judged, segment, rebased=False)
    if line is None or base is None:
        return margin_cells(None, state)
    close = Decimal(row.close_micros) / 1_000_000
    return margin_cells(lit_cells(close, line.value, base.value), state)


def _over(holding: Holding, settings: Settings) -> bool:
    """買値から大きく伸び、今日が高値の日で、することも判定の欠けも無い。"""
    signals = holding.signals
    if signals is None or signals.high_date is None or signals.high_date != signals.trade_date:
        return False
    surge = (
        settings.rotation_surge_pct
        if holding.segment is Segment.ROTATION
        else settings.multibagger_surge_pct
    )
    pct = holding_pct_from_entry(holding)
    if pct is None or pct < surge or actions_for(holding):
        return False
    return not any(
        shown.state in OPEN_STATES and not is_quiet_thesis(kind, shown)
        for kind, shown in signals.states.items()
    )


def _margin_gauge(holding: Holding, settings: Settings, overall: OverallState) -> Gauge:
    signals = holding.signals
    line, base = (None, None) if signals is None else _signal_edges(signals, holding.segment)
    close = None if signals is None else signals.close
    if overall is OverallState.SELL:
        lit: int | None = 0
    else:
        lit = (
            None
            if close is None or line is None or base is None
            else lit_cells(close, line.value, base.value)
        )
        if lit is None:
            line = base = None
    over = lit is not None and _over(holding, settings)  # 曇ったゲージはあふれない
    shown = close if line is not None and base is not None else None
    return Gauge(GaugeKind.MARGIN, _STATE[overall], lit, (), (), over, line, base, shown)


def _cut_cell(holding: Holding) -> Cell:
    signals = holding.signals
    if signals is None:
        return Cell.WAIT
    if any(a.event.kind is SignalKind.DIVIDEND_CUT for a in actions_for(holding)):
        return Cell.HIT
    shown = signals.states.get(SignalKind.DIVIDEND_CUT)
    if shown is not None and shown.state in OPEN_STATES:
        return Cell.WAIT
    if shown is not None and shown.state is ShownState.FIRED:
        return Cell.OFF
    return Cell.CLEAR


def holding_gauge(holding: Holding, settings: Settings) -> Gauge:
    """持っている銘柄 1 つのゲージ。"""
    overall = overall_state(holding)
    if holding.segment is not Segment.CORE:
        return _margin_gauge(holding, settings, overall)
    # 合図を組んであれば、当てる種別で会社か ETF かを見る（`kind` は ETF を取り違えうる）
    company = (
        holding.kind is not SecurityKind.ETF
        if holding.signals is None
        else SignalKind.DIVIDEND_CUT in holding.signals.states
    )
    names = ("減配",) if company else ()
    return Gauge(
        GaugeKind.RULES, _STATE[overall], None, (_cut_cell(holding),), names, False, None, None
    )


def over_since(days: Sequence[PriceDay], *, factor: Fraction, surge_pct: int) -> date | None:
    """あふれ始めた日。`days` は新しい順で、続きが途切れた所で止める。

    `factor` は、今の行での「画面の買値 ÷ 行の `entry_value`」。
    """
    since = None
    for row in days:
        if row.entry_value is None or row.entry_value <= 0 or row.high_date != row.day:
            break
        # 伸び（close ÷ (entry_value × factor) − 1）が surge_pct % 以上
        if row.close * 100 < row.entry_value * factor * (100 + surge_pct):
            break
        since = row.day
    return since
