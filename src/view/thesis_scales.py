"""仮説の見張る数字のものさし（仮説の画面と、銘柄の詳細の「仮説」の節が使う）。

基準は、仮説を置いた時の数字と、型の値（仮）から決まる。文は `thesis_lines.py`。
"""

from dataclasses import dataclass
from fractions import Fraction

from src.analysis.judgement import Check, Verdict
from src.analysis.thesis_checks import ThesisNumbers, ThesisType, break_parts
from src.view.material_rows import percent_text
from src.view.scale import ScaleView, Side, plain, scale
from src.view.thesis_lines import WatchLine


@dataclass(frozen=True)
class WatchItem:
    """見張る数字 1 つ。ものさしと、その下の 1 文。"""

    scale: ScaleView
    note: WatchLine | None = None


def _symbol(check: Check, *, good: Verdict) -> str:
    if check.verdict is Verdict.UNKNOWN:
        return "?"
    return "－" if check.verdict is good else "!"


def _span(base: Fraction, low: Fraction, high: Fraction) -> tuple[Fraction, Fraction]:
    """基準が端の外に出るときは、端を広げる。"""
    return min(low, base * 2), max(high, base * 2)


def _revenue_item(
    baseline: ThesisNumbers, now: ThesisNumbers | None, values: ThesisType
) -> WatchItem:
    today = None if now is None else now.revenue_growth
    base = baseline.revenue_growth
    note = None
    if now is not None:
        count = values.break_negative_quarters
        note = WatchLine(
            f"{count} 四半期続けてマイナスなら崩れ",
            _symbol(break_parts(baseline, now, values=values)["revenue"], good=Verdict.UNMET),
        )
    text = percent_text(today, signed=True)
    if base is None or base <= 0:
        return WatchItem(
            plain("売上成長率", None if today is None else text, note="前年同期比"), note
        )
    half = base / 2
    low, high = _span(half, Fraction(-1, 2), Fraction(1, 2))
    return WatchItem(
        scale(
            "売上成長率",
            today,
            text,
            base=half,
            base_name=percent_text(half, signed=True),
            side=Side.AT_LEAST,
            low=low,
            high=high,
            note="前年同期比",
        ),
        note,
    )


def _margin_item(
    baseline: ThesisNumbers, now: ThesisNumbers | None, values: ThesisType
) -> WatchItem:
    today = None if now is None else now.gross_margin
    base = baseline.gross_margin
    if base is None:
        text = None if today is None else percent_text(today)
        return WatchItem(plain("粗利益率", text, note="売上比"))
    floor = base - Fraction(values.confirm_margin_drop_pt, 100)
    cut = base - Fraction(values.break_margin_drop_pt, 100)
    note = None
    if now is not None:
        note = WatchLine(
            f"{percent_text(cut)} 以下に下がると崩れ",
            _symbol(break_parts(baseline, now, values=values)["margin"], good=Verdict.UNMET),
        )
    return WatchItem(
        scale(
            "粗利益率",
            today,
            percent_text(today),
            base=floor,
            base_name=percent_text(floor),
            side=Side.ABOVE,
            low=Fraction(0),
            high=Fraction(1),
            note="売上比",
        ),
        note,
    )


def _share_item(now: ThesisNumbers | None, values: ThesisType) -> WatchItem:
    today = None if now is None else now.share_change
    limit = Fraction(values.break_share_increase_pct, 100)
    return WatchItem(
        scale(
            "株式数増減",
            today,
            percent_text(today, signed=True),
            base=limit,
            base_name=f"+{values.break_share_increase_pct}%",
            side=Side.AT_MOST,
            low=Fraction(-1, 10),
            high=max(Fraction(1, 5), limit * 2),
            note="1 年",
        )
    )


def watch_items(
    baseline: ThesisNumbers, now: ThesisNumbers | None, values: ThesisType
) -> tuple[WatchItem, ...]:
    return (
        _revenue_item(baseline, now, values),
        _margin_item(baseline, now, values),
        _share_item(now, values),
    )
