"""1 銘柄の日足から、株価の材料を「足がそろっているときだけ」出す（作り直し② C 部。設計 4 章）。

毎日の処理の候補の判定（`candidate_run`）と、端末の「今の銘柄」の値（`candidate_list`）が同じ関数を使う。
式は `src/analysis/price_materials.py`。DB は読まない。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from fractions import Fraction

from src.analysis.price_materials import (
    MOVE_BARS,
    SURGE_BARS,
    Bar,
    average_daily_move,
    distance_from_high,
    excess_return,
    overextension,
    recent_surge,
    rise_from_low,
)
from src.market import us_market_calendar
from src.market.signal_inputs import SeriesBars

# 材料ごとに要る足の本数
HIGH_BARS = 252  # 高値からの距離・安値からの上昇
EXCESS_BARS = 127  # 指数に対する上昇率
OVER_BARS = 50  # 上がりすぎ


@dataclass(frozen=True)
class PriceMaterials:
    distance: Fraction | None = None
    excess: Fraction | None = None
    over: tuple[Fraction, Fraction, Fraction] | None = None
    surge: tuple[Fraction, Fraction] | None = None  # 過去半年の急騰
    rise: Fraction | None = None  # 1 年の安値からの上昇
    move: Fraction | None = None  # ふつうの 1 日の値動き


def window(bars: SeriesBars, end: date, count: int) -> tuple[Bar, ...] | None:
    """`end` から取引日をさかのぼった `count` 本（古い順）。

    誤りと分かった足の日は飛ばす。それ以外で足の無い取引日に当たったら None。
    """
    found: list[Bar] = []
    day = end
    while len(found) < count:
        close = bars.splits.get(day)
        if close is not None:
            found.append((day, close))
        elif us_market_calendar.is_trading_day(day) and day not in bars.bad_days:
            return None
        day -= timedelta(days=1)
    return tuple(reversed(found))


def price_excess(bars: SeriesBars, day: date, index: SeriesBars) -> Fraction | None:
    """指数に対する上昇率だけ（端末の「今の銘柄」の値）。`day` の足が使えない・足が足りないときは None。"""
    if day not in bars.splits:
        return None
    recent = window(bars, day, EXCESS_BARS)
    if recent is None or window(index, day, EXCESS_BARS) is None:
        return None
    return excess_return(recent, tuple(index.splits.items()))


def price_materials(bars: SeriesBars, day: date, index: SeriesBars) -> PriceMaterials:
    """`day` の足が使えない銘柄は、どれも出さない。足が足りない材料だけが None になる。"""
    if day not in bars.splits:
        return PriceMaterials()
    year = window(bars, day, HIGH_BARS)
    short = window(bars, day, OVER_BARS)
    half_year = window(bars, day, SURGE_BARS)
    month = window(bars, day, MOVE_BARS)
    return PriceMaterials(
        distance=None if year is None else distance_from_high(year),
        excess=price_excess(bars, day, index),
        over=None if short is None else overextension(short),
        surge=None if half_year is None else recent_surge(half_year),
        rise=None if year is None else rise_from_low(year),
        move=None if month is None else average_daily_move(month),
    )
