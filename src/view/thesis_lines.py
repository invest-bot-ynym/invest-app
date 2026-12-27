"""仮説の見張る数字を、画面と本文に出す文にする（作り直し③ 設計 11-1。純粋関数）。

`baseline` は仮説を置いた時の値、`now` は今の値。記号は、条件どおりなら －、外れた（当たった）なら !、
分からない・見張れないなら ?。型の値は仮のまま。
"""

from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction

from src.analysis.judgement import Check, Verdict
from src.analysis.thesis_checks import (
    ThesisNumbers,
    ThesisType,
    break_parts,
    confirm_parts,
    watchable_breaks,
    watchable_confirms,
)
from src.view import format as fmt

_HELD = "－"
_MISSED = "!"
_UNKNOWN = "?"
_NO_NOW = "今の値は分かりません"

_NO_QUARTERS = "売上の伸びは見張れません（売上の四半期が足りないため）"
_NO_MARGIN = "粗利益率は見張れません（粗利益のデータが無いため）"


@dataclass(frozen=True)
class WatchLine:
    text: str
    symbol: str


def _percent_of(value: Fraction) -> Decimal:
    return Decimal(value.numerator * 100) / Decimal(value.denominator)


def _growth(value: Fraction) -> str:
    """伸びと増減。+ も付ける。"""
    return fmt.signed_percent(_percent_of(value))


def _rate(value: Fraction) -> str:
    return fmt.percent(_percent_of(value))


def _current(value: Fraction | None) -> str:
    return _NO_NOW if value is None else f"今は {_rate(value)}"


def _symbol(check: Check | None, *, good: Verdict) -> str:
    if check is None or check.verdict is Verdict.UNKNOWN:
        return _UNKNOWN
    return _HELD if check.verdict is good else _MISSED


def confirm_lines(
    baseline: ThesisNumbers, now: ThesisNumbers | None, *, values: ThesisType
) -> tuple[WatchLine, ...]:
    """確かめる数字（満たしていれば良い）。"""
    watchable = watchable_confirms(baseline)
    parts = {} if now is None else confirm_parts(baseline, now, values=values)

    base_growth = baseline.revenue_growth
    if base_growth is not None and "revenue" in watchable:
        today = None if now is None else now.revenue_growth
        current = _NO_NOW if today is None else f"今は {_growth(today)}"
        revenue = WatchLine(
            f"売上の伸びが {_growth(base_growth / 2)} 以上を保つ（{current}）",
            _symbol(parts.get("revenue"), good=Verdict.MET),
        )
    elif base_growth is not None:
        revenue = WatchLine("売上の伸びは見張れません（置いた時の伸びが 0 以下のため）", _UNKNOWN)
    else:
        revenue = WatchLine(_NO_QUARTERS, _UNKNOWN)

    base_margin = baseline.gross_margin
    if base_margin is not None and "margin" in watchable:
        floor = base_margin - Fraction(values.confirm_margin_drop_pt, 100)
        margin = WatchLine(
            f"粗利益率が {_rate(floor)} より上を保つ"
            f"（{_current(None if now is None else now.gross_margin)}）",
            _symbol(parts.get("margin"), good=Verdict.MET),
        )
    else:
        margin = WatchLine(_NO_MARGIN, _UNKNOWN)
    return (revenue, margin)


def break_lines(
    baseline: ThesisNumbers, now: ThesisNumbers | None, *, values: ThesisType
) -> tuple[WatchLine, ...]:
    """崩れた条件（当たると悪い）。"""
    # 売上の伸びと株式数は今の値だけで決まるので、置いた時に無くても、今の値があれば見張れる
    watchable = watchable_breaks(baseline)
    if now is not None:
        watchable |= watchable_breaks(now) - {"margin"}
    parts = {} if now is None else break_parts(baseline, now, values=values)

    if "revenue" in watchable:
        today = None if now is None else now.revenue_growth
        prior = None if now is None or len(now.revenue_growths) < 2 else now.revenue_growths[-2]
        current = (
            _NO_NOW
            if today is None or prior is None
            else f"1 つ前は {_growth(prior)}、今は {_growth(today)}"
        )
        revenue = WatchLine(
            f"売上の伸びが {values.break_negative_quarters} 四半期続けてマイナスになる（{current}）",
            _symbol(parts.get("revenue"), good=Verdict.UNMET),
        )
    else:
        revenue = WatchLine(_NO_QUARTERS, _UNKNOWN)

    base_margin = baseline.gross_margin
    if base_margin is not None and "margin" in watchable:
        floor = base_margin - Fraction(values.break_margin_drop_pt, 100)
        margin = WatchLine(
            f"粗利益率が {_rate(floor)} 以下に下がる"
            f"（{_current(None if now is None else now.gross_margin)}）",
            _symbol(parts.get("margin"), good=Verdict.UNMET),
        )
    else:
        margin = WatchLine(_NO_MARGIN, _UNKNOWN)

    if "shares" in watchable:
        change = None if now is None else now.share_change
        current = _NO_NOW if change is None else f"今は {_growth(change)}"
        shares = WatchLine(
            f"株式数が 1 年で {values.break_share_increase_pct}% を超えて増える（{current}）",
            _symbol(parts.get("shares"), good=Verdict.UNMET),
        )
    else:
        shares = WatchLine("株式数は見張れません（株式数のデータが無いため）", _UNKNOWN)
    return (revenue, margin, shares)
