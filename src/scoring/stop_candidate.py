"""R4（逆指値候補）の純粋関数（設計2章 R4・9-5章。Phase 3c-6 Task 4）。

値はすべて `Fraction` のまま扱い、丸めない（表示だけで丸める）。
固定の率では決めず、直近スイング安値・重要支持線・SMA50・SMA20 から
候補価格を計算し、R1 の利益保護段階（`ProtectionStage`）ごとに選び方を変える。
"""

from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction

from src.scoring.price_structure import (
    DailyBar,
    important_support,
    swing_low_indices,
    wilder_atr,
)
from src.scoring.rotation_parts import ProtectionStage
from src.scoring.technical_indicators import simple_moving_average

# ATR の係数（9-5章の表のとおり。書き足すときは先に9-5章を直す）
SWING_LOW_ATR_MULTIPLIER = Fraction(1)  # 直近スイング安値の候補。NORMAL〜ACTIVE_PROTECTION
SWING_LOW_ATR_MULTIPLIER_TRAILING = Fraction(1, 2)  # TRAILING_PROTECTION は係数を小さくする
NEAR_LEVEL_ATR_MULTIPLIER = Fraction(1, 2)  # 重要支持線・SMA50・SMA20の「少し下」


@dataclass(frozen=True)
class StopCandidate:
    """逆指値候補（2章 R4）。"""

    price: Fraction
    basis: str  # "swing_low_atr" / "support" / "sma50" / "sma20" / "previous"
    pct_from_close: Fraction  # price / close − 1（負）
    pct_vs_cost: Fraction | None  # price / average_cost − 1


def _swing_low_atr_price(
    bars: Sequence[DailyBar], atr: Fraction | None, multiplier: Fraction
) -> Fraction | None:
    """直近の確定スイング安値 − ATR14 × 係数。スイング安値か ATR が無ければ None。"""
    if atr is None:
        return None
    indices = swing_low_indices(bars)
    if not indices:
        return None
    recent_low = bars[indices[-1]].low
    return recent_low - atr * multiplier


def _near_level_price(level: Fraction | None, atr: Fraction | None) -> Fraction | None:
    """支持線・SMA の「少し下」= 水準 − ATR14 × 0.5。水準か ATR が無ければ None。"""
    if level is None or atr is None:
        return None
    return level - atr * NEAR_LEVEL_ATR_MULTIPLIER


def stop_candidate(
    bars: Sequence[DailyBar],
    *,
    stage: ProtectionStage,
    average_cost: Fraction | None,
    previous_max: Fraction | None,
) -> StopCandidate | None:
    """逆指値候補を選ぶ（2章 R4・9-5章）。

    候補の集合と選び方は段階ごとに違う:
    - `NORMAL` / `PROTECTION_READY`: スイング安値−ATR×1.0・支持線−ATR×0.5・SMA50−ATR×0.5 の
      **いちばん低い有効候補**
    - `ACTIVE_PROTECTION`: 上の3つ＋SMA20−ATR×0.5 の**いちばん高い有効候補**
    - `TRAILING_PROTECTION`: 同じ4候補だが、スイング安値側の ATR 係数は 0.5

    有効な候補は「計算に要る値がそろい、現在値（最後の終値）より低い」もの。
    有効候補が1つも無ければ `None`。

    `ACTIVE_PROTECTION` 以上では守る利益を減らさないため、`previous_max` が
    今回選んだ候補より高く、かつ現在値未満なら `previous_max` を使う（basis="previous"）。
    `previous_max` が現在値以上なら意味をなさないので今回の候補を使う。
    `NORMAL` / `PROTECTION_READY` では `previous_max` を使わない。
    """
    if not bars:
        return None
    close = bars[-1].close
    atr = wilder_atr(bars)
    closes = [bar.close for bar in bars]

    swing_multiplier = (
        SWING_LOW_ATR_MULTIPLIER_TRAILING
        if stage is ProtectionStage.TRAILING_PROTECTION
        else SWING_LOW_ATR_MULTIPLIER
    )
    candidates: list[tuple[Fraction, str]] = []

    swing_price = _swing_low_atr_price(bars, atr, swing_multiplier)
    if swing_price is not None:
        candidates.append((swing_price, "swing_low_atr"))

    support_price = _near_level_price(important_support(bars), atr)
    if support_price is not None:
        candidates.append((support_price, "support"))

    sma50_price = _near_level_price(simple_moving_average(closes, 50), atr)
    if sma50_price is not None:
        candidates.append((sma50_price, "sma50"))

    if stage >= ProtectionStage.ACTIVE_PROTECTION:
        sma20_price = _near_level_price(simple_moving_average(closes, 20), atr)
        if sma20_price is not None:
            candidates.append((sma20_price, "sma20"))

    valid = [(price, basis) for price, basis in candidates if price < close]
    if not valid:
        return None

    if stage >= ProtectionStage.ACTIVE_PROTECTION:
        price, basis = max(valid, key=lambda item: item[0])
        if previous_max is not None and previous_max < close and previous_max > price:
            price, basis = previous_max, "previous"
    else:
        price, basis = min(valid, key=lambda item: item[0])

    pct_from_close = price / close - 1
    pct_vs_cost = (
        price / average_cost - 1 if average_cost is not None and average_cost > 0 else None
    )
    return StopCandidate(
        price=price, basis=basis, pct_from_close=pct_from_close, pct_vs_cost=pct_vs_cost
    )
