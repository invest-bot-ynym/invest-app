"""価格構造の純粋関数（設計 9-1章・6-4章。Phase 3c-6 Task 1）。

⚠ ここで扱う「日足」は分割調整後（`splits`）の系列を渡すこと。
値はすべて `Fraction` で持ち、丸めない（表示だけで丸める）。
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from fractions import Fraction

from src.scoring.technical_indicators import simple_moving_average

SWING_SPAN = 5  # 前後5本（9-1）
SWING_LOOKBACK = 126  # スイング高安値を探す範囲（9-1）
SUPPORT_WINDOW = 60  # 重要支持線を探す範囲（9-1）
ATR_PERIOD = 14


@dataclass(frozen=True)
class DailyBar:
    """分割調整後の日足1本。"""

    bar_date: date
    high: Fraction
    low: Fraction
    close: Fraction
    volume: int | None


def wilder_atr(bars: Sequence[DailyBar], period: int = ATR_PERIOD) -> Fraction | None:
    """Wilder の ATR（9-1章）。

    真の値幅（TR）は前日終値を使うため、n 本の日足から n-1 本の TR しか作れない。
    最初の値は最初の period 本の TR の単純平均、以降は
    `平均 = (前の平均 * (period-1) + 今回の TR) / period` で更新する。
    TR が period 本に満たなければ `None`。
    """
    if period <= 0:
        raise ValueError(f"period は正の整数であること（受け取った値: {period}）")
    n = len(bars)
    if n <= period:
        return None
    trs: list[Fraction] = []
    for i in range(1, n):
        prev_close = bars[i - 1].close
        high = bars[i].high
        low = bars[i].low
        trs.append(max(high - low, abs(high - prev_close), abs(low - prev_close)))
    atr = sum(trs[:period], Fraction(0)) / period
    for tr in trs[period:]:
        atr = (atr * (period - 1) + tr) / period
    return atr


def swing_low_indices(bars: Sequence[DailyBar]) -> tuple[int, ...]:
    """確定したスイング安値の位置（昇順・9-1章）。

    前後 `SWING_SPAN` 本の安値よりも厳密に低い日足だけを対象にする。
    直近 `SWING_SPAN` 本は後ろがそろわないため確定しない。
    候補として探すのは直近 `SWING_LOOKBACK` 本だけ（それより前は候補にしない。
    比較に使う前後の日足そのものは範囲の外にあってもよい）。
    """
    n = len(bars)
    start = max(0, n - SWING_LOOKBACK)
    result: list[int] = []
    for i in range(start, n):
        if i - SWING_SPAN < 0 or i + SWING_SPAN > n - 1:
            continue
        low = bars[i].low
        if all(low < bars[j].low for j in range(i - SWING_SPAN, i)) and all(
            low < bars[j].low for j in range(i + 1, i + SWING_SPAN + 1)
        ):
            result.append(i)
    return tuple(result)


def swing_high_indices(bars: Sequence[DailyBar]) -> tuple[int, ...]:
    """確定したスイング高値の位置（昇順・9-1章。判定はスイング安値の逆）。"""
    n = len(bars)
    start = max(0, n - SWING_LOOKBACK)
    result: list[int] = []
    for i in range(start, n):
        if i - SWING_SPAN < 0 or i + SWING_SPAN > n - 1:
            continue
        high = bars[i].high
        if all(high > bars[j].high for j in range(i - SWING_SPAN, i)) and all(
            high > bars[j].high for j in range(i + 1, i + SWING_SPAN + 1)
        ):
            result.append(i)
    return tuple(result)


def important_support(bars: Sequence[DailyBar]) -> Fraction | None:
    """重要支持線（9-1章）。直近 `SUPPORT_WINDOW` 本の確定スイング安値の最小。無ければ `None`。"""
    n = len(bars)
    start = max(0, n - SUPPORT_WINDOW)
    lows = [bars[i].low for i in swing_low_indices(bars) if i >= start]
    return min(lows) if lows else None


def closes_below_sma(closes: Sequence[Fraction], period: int, days: int) -> bool | None:
    """直近 `days` 本すべてで「その日の終値 < その日までの `period` 本 SMA」なら `True`（9-1章）。

    1本でも SMA 以上なら `False`。本数が `period + days - 1` 未満なら `None`。
    """
    n = len(closes)
    if n < period + days - 1:
        return None
    for idx in range(n - days, n):
        window = closes[idx - period + 1 : idx + 1]
        sma = simple_moving_average(window, period)
        if sma is None:
            return None
        if closes[idx] >= sma:
            return False
    return True


def long_trend_collapse(closes: Sequence[Fraction]) -> bool | None:
    """長期 Trend 崩壊（`2026-08-24-scoring-design.md` 6-4章。9-2章の `TREND_BROKEN` 前半と同じ）。

    `closes_below_sma(closes, 200, 5)` かつ 最新の SMA50 < SMA200。
    どちらかが判定できなければ `None`。**片方だけでは `False`**（両方そろって成立）。
    """
    below = closes_below_sma(closes, 200, 5)
    if below is None:
        return None
    sma50 = simple_moving_average(closes, 50)
    sma200 = simple_moving_average(closes, 200)
    if sma50 is None or sma200 is None:
        return None
    return below and sma50 < sma200
