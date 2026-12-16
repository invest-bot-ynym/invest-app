"""線形スケール・余白・目盛り（計画 `docs/plans/2026-09-24-3d1-price-chart.md` Task 2）。

数値は `Fraction` のまま扱い、SVG の座標へ写す最後の一歩だけ float にする
（`Global Constraints`）。
"""

import math
from dataclasses import dataclass
from fractions import Fraction

# nice_ticks が試す刻みの係数（× 10^k）。
_NICE_MULTIPLIERS = (Fraction(1), Fraction(2), Fraction(5, 2), Fraction(5))


@dataclass(frozen=True)
class LinearScale:
    """`[domain_lo, domain_hi]` を `[range_lo, range_hi]` へ線形に写す。"""

    domain_lo: Fraction
    domain_hi: Fraction
    range_lo: float
    range_hi: float

    def map(self, value: Fraction) -> float:
        """`value` を range 上の座標（float）にする。domain の幅が0なら中央を返す。"""
        if self.domain_lo == self.domain_hi:
            return (self.range_lo + self.range_hi) / 2
        ratio = (value - self.domain_lo) / (self.domain_hi - self.domain_lo)
        return self.range_lo + float(ratio) * (self.range_hi - self.range_lo)


def padded(
    lo: Fraction, hi: Fraction, ratio: Fraction = Fraction(5, 100)
) -> tuple[Fraction, Fraction]:
    """`[lo, hi]` の上下に余白を足す。幅が0のときは0除算にならない値を使う。"""
    width = hi - lo
    if width == 0:
        pad = abs(lo) * ratio if lo != 0 else Fraction(1)
    else:
        pad = width * ratio
    return lo - pad, hi + pad


def nice_ticks(lo: Fraction, hi: Fraction) -> tuple[Fraction, ...]:
    """`[lo, hi]` に入る目盛りが3〜5本になる最小の刻みを選んで返す。

    刻みは `{1, 2, 2.5, 5} × 10^k` から探す。該当が無ければ `(lo, hi)`。
    """
    if lo > hi:
        lo, hi = hi, lo
    span = hi - lo
    if span <= 0:
        return (lo, hi)

    # ⚠ 本数は割り算で先に数え、3〜5本の刻みだけ目盛りを作る。細かい刻みの候補で
    # 目盛りを1本ずつ数え上げると、1回の描画に約300msかかった（2026-09-24 実測）
    for step in sorted(_candidate_steps(span)):
        count = math.floor(hi / step) - math.ceil(lo / step) + 1
        if 3 <= count <= 5:
            return _ticks_for_step(lo, hi, step)
    return (lo, hi)


def _candidate_steps(span: Fraction) -> list[Fraction]:
    """span の桁を中心に、前後に余裕を持たせた刻みの候補を返す。"""
    magnitude = float(span)
    exponent = math.floor(math.log10(magnitude)) if magnitude > 0 else 0
    steps: list[Fraction] = []
    for k in range(exponent - 4, exponent + 5):
        power = Fraction(10) ** k
        steps.extend(multiplier * power for multiplier in _NICE_MULTIPLIERS)
    return steps


def _ticks_for_step(lo: Fraction, hi: Fraction, step: Fraction) -> tuple[Fraction, ...]:
    """`step` の倍数のうち `[lo, hi]` に入るものを昇順で返す。"""
    first_multiple = math.ceil(lo / step)
    ticks: list[Fraction] = []
    n = first_multiple
    while step * n <= hi:
        ticks.append(step * n)
        n += 1
    return tuple(ticks)
