"""市場の数字（S&P 500 の位置・市場の広がり・業種の強さ）。参考の表示だけに使い、候補の条件にも合図にも使わない。

設計 28 章（docs/specs/2026-12-20-analysis-rebuild-design.md）。先頭の import は標準ライブラリと `src.analysis`
だけ（Pyodide でも動く）。数は Fraction で計算し、外へ出すのは丸めた整数だけ（元の株価に戻せない値にする）。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from fractions import Fraction
from math import ceil, floor

from src.analysis.candidates import MIN_DISTANCE_FROM_HIGH
from src.analysis.price_materials import Bars, distance_from_high

AVERAGE_BARS = 200  # S&P 500 の位置を見る平均
STOCK_AVERAGE_BARS = 50  # 広がりを見る、銘柄ごとの平均
STOCK_BARS = 252  # 広がりに数える銘柄に要る足の本数（1 年の高値）
WEEK = 5  # 「1 週間前」の取引日の数
SECTOR_SPANS = (5, 20, 60)
# 広がりを出すのに要る銘柄の数。少ないと 1 銘柄で割合が大きく動く
MIN_BREADTH_STOCKS = 100

# 業種の ETF（State Street の Select Sector 11 本。S&P 500 の会社を業種ごとに分けたもの）。並びは GICS の順
SECTOR_SYMBOLS = ("XLE", "XLB", "XLI", "XLY", "XLP", "XLV", "XLF", "XLK", "XLC", "XLU", "XLRE")


@dataclass(frozen=True)
class IndexPosition:
    """S&P 500 の ETF の終値 ÷ 200 日平均 − 1（1 が 0.1%。0 から遠い側へ丸める）。"""

    now: int
    week: int


@dataclass(frozen=True)
class Breadth:
    """株価を取った銘柄のうちの割合（1 が 1%）。`stocks` は、2 つの日の両方で 1 年ぶんの足がそろう銘柄の数。"""

    stocks: int
    above_average: int
    above_average_week: int
    near_high: int
    near_high_week: int


@dataclass(frozen=True)
class SectorStrength:
    """業種の ETF の上昇率 − S&P 500 の ETF の上昇率（1 が 0.1%）。足りない期間は None。"""

    symbol: str
    d5: int | None
    d20: int | None
    d60: int | None


@dataclass(frozen=True)
class MarketFigures:
    week_date: date  # 「1 週間前」の取引日
    index: IndexPosition | None
    breadth: Breadth | None
    sectors: tuple[SectorStrength, ...]


def index_over_average(closes: Bars) -> int | None:
    """最後の終値 ÷ 直近 200 本の平均 − 1（0.1% 刻み）。足が足りなければ None。

    0 から遠い側へ丸めるのは、平均の上か下かを、丸めた値だけで読めるようにするため。
    """
    recent = closes[-AVERAGE_BARS:]
    average = sum((close for _, close in recent), Fraction(0)) / AVERAGE_BARS
    if len(recent) < AVERAGE_BARS or average <= 0:
        return None
    value = (closes[-1][1] / average - 1) * 1000
    return ceil(value) if value > 0 else floor(value)


def relative_return(
    start: Fraction, end: Fraction, index_start: Fraction, index_end: Fraction
) -> int | None:
    """同じ期間の上昇率の差（0.1% 刻み）。"""
    if start <= 0 or index_start <= 0:
        return None
    return round((end / start - index_end / index_start) * 1000)


def _share(flags: Sequence[bool]) -> int:
    return round(Fraction(sum(flags), len(flags)) * 100)


def _above_average(closes: Bars) -> bool:
    recent = closes[-STOCK_AVERAGE_BARS:]
    return closes[-1][1] * len(recent) > sum((close for _, close in recent), Fraction(0))


def _near_high(closes: Bars) -> bool:
    distance = distance_from_high(closes, window=STOCK_BARS)
    return distance is not None and distance >= MIN_DISTANCE_FROM_HIGH


def breadth(stocks: Sequence[tuple[Bars, Bars]]) -> Breadth | None:
    """`stocks` は銘柄ごとの（今日まで, 1 週間前まで）の 252 本。銘柄が少なければ None。

    同じ銘柄の集まりで 2 つの日を比べる（日ごとに集まりが替わると、割合の差が値動きによるものか分からない）。
    """
    if len(stocks) < MIN_BREADTH_STOCKS:
        return None
    return Breadth(
        stocks=len(stocks),
        above_average=_share([_above_average(now) for now, _ in stocks]),
        above_average_week=_share([_above_average(week) for _, week in stocks]),
        near_high=_share([_near_high(now) for now, _ in stocks]),
        near_high_week=_share([_near_high(week) for _, week in stocks]),
    )
