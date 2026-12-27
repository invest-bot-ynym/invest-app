"""日足の終値の「飛び」を見分ける（作り直し② B 部の計画の判断 33）。

株価の提供元の日足には、1 日だけ何倍にもなって翌日に戻る誤った足が、まれに混ざる。そのまま判定すると、
下への飛びで売りの合図が出て、上への飛びは「買ってからの高値」に残る。1 日の足だけでは本物の急落と
見分けられないので、次の取引日の足がどちらの水準にあるかで決める。

先頭の import は標準ライブラリだけ（Pyodide でも動く）。
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from enum import StrEnum
from fractions import Fraction

# 直前の正しい足のこの倍数以上か、その逆数以下なら飛び。同じ水準かも、同じ境目で決める
JUMP_RATIO = Fraction(3, 2)


class BarState(StrEnum):
    GOOD = "good"
    BAD = "bad"  # 1 日だけの誤り。判定にも高値にも使わない
    PENDING = "pending"  # 次の足が来るまで分からない


def _gap(a: Fraction, b: Fraction) -> Fraction:
    """2 つの水準の開き（大きいほう ÷ 小さいほう。同じなら 1）。JUMP_RATIO 未満なら同じ水準とみなす。"""
    return max(a, b) / min(a, b)


def classify_bars(closes: Sequence[tuple[date, Fraction]]) -> dict[date, BarState]:
    """古い順の終値を、使える足・誤りの足・まだ分からない足に分ける（日付 → 状態。順はそのまま）。

    飛んだ足の後は、次のどちらかになるまで待つ: 飛ぶ前の水準に戻る（間の足は全部誤り）・同じ水準が 2 日続く
    （その 2 日は本物。それより前の、どちらの水準でもない足は誤り）。両方に当てはまる値は、近いほうを採る
    （同じ近さなら本物。本物の急落が翌日に少し戻ったとき、合図を落とさないため）。どちらにもならずに足が尽きたら、
    飛んだ足から後は全部 PENDING。2 日続いた誤りは見分けられない（本物とみなす）。
    """
    for (before, _), (after, _) in zip(closes, closes[1:], strict=False):
        if after <= before:
            raise ValueError(f"終値は古い順・日付の重なりなしで渡す: {before} の次が {after}")
    states: dict[date, BarState] = {}
    good: Fraction | None = None
    waiting: list[tuple[date, Fraction]] = []
    for day, close in closes:
        if close <= 0:
            raise ValueError(f"終値は 0 より大きい: {day}")
        from_good = Fraction(1) if good is None else _gap(good, close)
        from_jump = _gap(waiting[-1][1], close) if waiting else None
        if from_jump is not None and from_jump < JUMP_RATIO and from_jump <= from_good:
            states.update((d, BarState.BAD) for d, _ in waiting[:-1])
            states[waiting[-1][0]] = BarState.GOOD
        elif from_good < JUMP_RATIO:
            states.update((d, BarState.BAD) for d, _ in waiting)
        else:
            states[day] = BarState.PENDING
            waiting.append((day, close))
            continue
        waiting = []
        states[day] = BarState.GOOD
        good = close
    return states


def classify_ratios(ratios: Sequence[tuple[date, Fraction]]) -> dict[date, BarState]:
    """古い順の「調整なし ÷ 分割調整」を、同じ決まりで分ける。どちらか片方の系列だけの誤りを見つける。

    この比が変わるのは分割の日だけなので、1 日だけ変わって戻ったら、その日の足は誤り。
    分割調整の値はいちばん新しい日の株数にそろえてあるので、いちばん新しい日の比が 1 なら、
    そこで変わっていても本物の分割（翌日を待たない）。
    """
    states = classify_bars(ratios)
    waiting = [day for day, state in states.items() if state is BarState.PENDING]
    if waiting and _gap(ratios[-1][1], Fraction(1)) < JUMP_RATIO:
        states.update((day, BarState.BAD) for day in waiting)
        states[waiting[-1]] = BarState.GOOD
    return states
