"""相対評価の Percentile Rank（設計 5-2章）。

⚠ **段階値へ丸めない。**
⚠ **向きを式の中の符号反転で表現しない**（正本 5-2章）。
向きに従って「低評価側を順位1」と決めてから r を数える。ここでは
`higher_is_better=False` のときに比較の向きだけを入れ替える形で実装している。
"""

from collections.abc import Sequence
from fractions import Fraction


def percentile_ranks(
    values: Sequence[Fraction], *, higher_is_better: bool = True
) -> list[Fraction]:
    """母集団の各値に Percentile（0〜100）を付けて、入力と同じ並び順で返す。

    - `N == 0`: 空リスト
    - `N == 1`: `[Fraction(50)]`（⚠ 100 にしない。正本 5-2章）
    - `N >= 2`: `100 × (r − 1) / (N − 1)`。`r` は低評価側から数えた midrank

    同値には順位の平均（midrank）を全員へ配る。
    ⚠ 同値へ別々の順位を振ると、並び順という無意味な情報がスコアに乗る。
    """
    n = len(values)
    if n == 0:
        return []
    if n == 1:
        return [Fraction(50)]

    # 低評価側から数えるので、高いほど高得点なら昇順、低いほど高得点なら降順。
    # ⚠ 値そのものの符号は変えない（正本の「符号を反転させない」）。
    ordered = sorted(values, reverse=not higher_is_better)

    # 値 → midrank。同値の順位（1始まり）の平均を配る。
    midranks: dict[Fraction, Fraction] = {}
    index = 0
    while index < n:
        end = index
        while end + 1 < n and ordered[end + 1] == ordered[index]:
            end += 1
        # ordered[index..end] が同値。順位は index+1 .. end+1
        midranks[ordered[index]] = Fraction((index + 1) + (end + 1), 2)
        index = end + 1

    return [
        Fraction(100) * (midranks[v] - 1) / (n - 1)
        for v in values
    ]
