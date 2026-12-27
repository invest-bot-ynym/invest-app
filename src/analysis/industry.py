"""業種の強さ（設計 4 章「業種の強さ」）。

株価を取った銘柄のうち、同じ業種（SIC の上 2 桁）で自分を除いた銘柄の値（指数に対する上昇率）の
中央値。ほかの銘柄が 3 社に満たない業種では `None`（この条件を資格に数えない）。
先頭の import は標準ライブラリだけ（Pyodide で読む）。
"""

from collections.abc import Mapping
from fractions import Fraction

MIN_OTHERS = 3


def _median(values: list[Fraction]) -> Fraction:
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2 == 1:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2


def industry_strength(
    own_symbol: str,
    sic2_by_symbol: Mapping[str, int | None],
    value_by_symbol: Mapping[str, Fraction | None],
) -> Fraction | None:
    """同じ業種の、自分を除いた値のある銘柄の中央値。3 つ未満・自分の業種が分からないときは `None`。

    `sic2_by_symbol` は SIC の上 2 桁、`value_by_symbol` は「指数に対する上昇率」。
    値が `None` の銘柄は数えない。偶数個のときは真ん中の 2 つの平均。
    """
    own_sic2 = sic2_by_symbol.get(own_symbol)
    if own_sic2 is None:
        return None
    others: list[Fraction] = []
    for symbol, sic2 in sic2_by_symbol.items():
        if symbol == own_symbol or sic2 != own_sic2:
            continue
        value = value_by_symbol.get(symbol)
        if value is not None:
            others.append(value)
    if len(others) < MIN_OTHERS:
        return None
    return _median(others)
