"""チャートの期間（3m/6m/1y。計画 `docs/plans/2026-09-24-3d1-price-chart.md` Task 2、
設計 `docs/specs/2026-09-24-3d-charts-design.md` 2-5章）。

`?period=` の値と対応する。既定は6mで、不正な値・None は既定へ戻す
（利用者が触る URL なので404にしない。`/holdings` の並べ替えと同じ扱い）。
"""

from enum import Enum


class ChartPeriod(Enum):
    """期間の選択肢。`key` が `?period=` の値、`days` が営業日数、`label` が表示文字。"""

    M3 = ("3m", 63, "3か月")
    M6 = ("6m", 126, "6か月")
    Y1 = ("1y", 252, "1年")

    def __init__(self, key: str, days: int, label: str) -> None:
        self.key = key
        self.days = days
        self.label = label


DEFAULT_PERIOD = ChartPeriod.M6


def parse_period(value: str | None) -> ChartPeriod:
    """`?period=` の値を `ChartPeriod` に直す。不正な値・None は既定（6m）に戻す。"""
    if value is None:
        return DEFAULT_PERIOD
    for period in ChartPeriod:
        if period.key == value:
            return period
    return DEFAULT_PERIOD
