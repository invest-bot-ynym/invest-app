"""業種の偏り（設計 8 章）。持っている銘柄を、業種（SIC の上 2 桁）ごとに数える。

資産の偏りではなく銘柄の数。先頭の import は標準ライブラリだけ（Pyodide でも動く）。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

MIN_SYMBOLS = 2


@dataclass(frozen=True)
class Group:
    sic2: int
    symbols: tuple[str, ...]


def same_industry(sic2_by_symbol: Mapping[str, int | None]) -> tuple[Group, ...]:
    """2 銘柄以上ある業種（多い順。同じ数なら業種の番号の順）。業種の分からない銘柄は数えない。"""
    found: dict[int, list[str]] = {}
    for symbol in sorted(sic2_by_symbol):
        sic2 = sic2_by_symbol[symbol]
        if sic2 is not None:
            found.setdefault(sic2, []).append(symbol)
    groups = [Group(sic2, tuple(names)) for sic2, names in found.items() if len(names) >= MIN_SYMBOLS]
    return tuple(sorted(groups, key=lambda g: (-len(g.symbols), g.sic2)))
