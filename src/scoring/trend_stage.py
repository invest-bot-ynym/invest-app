"""Trend Stage 8段の判定（設計 9-2章。Phase 3c-6 Task 2）。

下降側の材料 D1〜D8 から `TREND_BROKEN` / `TREND_WEAKENING` を判定し、
それに当たらなければ上昇側6段（MVP では表示だけ）を判定する。

⚠ 欠損（`UNAVAILABLE`）は「`MET` とみなした場合と `NOT_MET` とみなした場合で
結果が変わるか」を **材料数の上限・下限**で判定する（組み合わせを総当たりしない。9-2章）。
結果が変わりうるときは `stage=None` にし、`missing` に理由を並べる。

値はすべて `Fraction` のまま扱い、丸めない（表示だけで丸める）。
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from fractions import Fraction

from src.scoring.price_structure import (
    SWING_LOOKBACK,
    DailyBar,
    closes_below_sma,
    important_support,
    long_trend_collapse,
    swing_high_indices,
    swing_low_indices,
)
from src.scoring.technical_indicators import macd, simple_moving_average, wilder_rsi

REQUIRED_BARS = 220  # SMA200 ＋ 傾きと定着を見る20本（9-1）

# --- 9-2章の閾値（数値はここに書く以外を足さない） ---
D6_VOLUME_RATIO = Fraction(125, 100)  # 下落日平均出来高 ≥ 上昇日平均出来高 × 1.25
D7_RS_THRESHOLD = Fraction(-5)  # RS 1か月 < −5pt
D8_RSI_THRESHOLD = Fraction(40)  # RSI14 < 40
TREND_BROKEN_MATERIAL_COUNT = 3  # D4 MET ∧（D2 か D3 が MET）∧ MET が3つ以上
TREND_WEAKENING_MATERIAL_COUNT = 2  # MET が2つ以上
EXTENDED_GAIN_THRESHOLD = Fraction(60, 100)  # 起点からの上昇率 ≥ 60%
EXTENDED_OVERHEAT_THRESHOLD = Fraction(20, 100)  # 過熱度 ≥ 20%
EXTENDED_RSI_THRESHOLD = Fraction(70)  # RSI14 ≥ 70
CONFIRMED_WEEKS_THRESHOLD = 8  # 経過週数 ≥ 8
CONFIRMED_GAIN_THRESHOLD = Fraction(30, 100)  # 起点からの上昇率 ≥ 30%
EARLY_GAIN_LOWER = Fraction(10, 100)  # 上昇率 10%以上
EARLY_GAIN_UPPER = Fraction(30, 100)  # 上昇率 30%未満
EARLY_WEEKS_THRESHOLD = 8  # 経過週数 < 8
SMA50_PRIOR_LOOKBACK = 20  # 「SMA50 が20本前より高い」の20本（EARLY-STRONG）

_D_CODES = tuple(f"D{i}" for i in range(1, 9))


class Condition(StrEnum):
    MET = "met"
    NOT_MET = "not_met"
    UNAVAILABLE = "unavailable"


class TrendStage(StrEnum):
    PRE_BREAKOUT = "PRE-BREAKOUT"
    EARLY_CANDIDATE = "EARLY-CANDIDATE"
    EARLY = "EARLY"
    EARLY_STRONG = "EARLY-STRONG"
    CONFIRMED = "CONFIRMED"
    EXTENDED = "EXTENDED"
    TREND_WEAKENING = "TREND_WEAKENING"
    TREND_BROKEN = "TREND_BROKEN"


@dataclass(frozen=True)
class TrendAssessment:
    stage: TrendStage | None  # None = UNAVAILABLE（判定不能）
    materials: Mapping[str, Condition]  # "D1"〜"D8"
    long_trend_collapse: bool | None
    start_date: date | None  # 起点
    weeks_since_start: int | None
    gain_from_start: Fraction | None  # 0.25 = +25%
    overheat: Fraction | None  # 終値 / SMA50 − 1
    missing: tuple[str, ...]  # UNAVAILABLE の理由（画面に並べる）


def _condition_from_bool(value: bool | None) -> Condition:
    if value is None:
        return Condition.UNAVAILABLE
    return Condition.MET if value else Condition.NOT_MET


def _kleene_and(a: bool | None, b: bool | None) -> bool | None:
    """3値論理の AND（`None`＝不確定）。"""
    if a is False or b is False:
        return False
    if a is None or b is None:
        return None
    return True


def _kleene_or(a: bool | None, b: bool | None) -> bool | None:
    """3値論理の OR（`None`＝不確定）。"""
    if a is True or b is True:
        return True
    if a is None or b is None:
        return None
    return False


def _met_count_state(threshold: int, met: int, unavailable: int) -> bool | None:
    """MET が `threshold` 個以上かを、材料数の上限・下限だけで判定する（9-2章）。"""
    if met >= threshold:
        return True
    if met + unavailable < threshold:
        return False
    return None


def _as_bool(condition: Condition) -> bool | None:
    if condition is Condition.UNAVAILABLE:
        return None
    return condition is Condition.MET


def _trend_broken_material_branch(materials: Mapping[str, Condition], met: int, unavailable: int) -> bool | None:
    """`D4 が MET ∧（D2 か D3 が MET）∧ MET の材料が3つ以上` の確定/不確定（9-2章）。

    価格構造の割れ（D2 スイング安値割れ・D3 支持線割れ）を必須にするのは、
    D1（高値の切り下げ）・D5・D7 のような相対的な弱さだけで `TREND_BROKEN` に
    しないため（2026-09-24 に本番コピーで、構造の割れが無いまま BROKEN になる銘柄が
    D4 経路の過半だったことを確認して足した）。
    """
    structural = _kleene_or(_as_bool(materials["D2"]), _as_bool(materials["D3"]))
    count = _met_count_state(TREND_BROKEN_MATERIAL_COUNT, met, unavailable)
    return _kleene_and(_kleene_and(_as_bool(materials["D4"]), structural), count)


def _unavailable_material_codes(materials: Mapping[str, Condition]) -> tuple[str, ...]:
    return tuple(code for code in _D_CODES if materials[code] is Condition.UNAVAILABLE)


def _assess_d1(bars: Sequence[DailyBar]) -> Condition:
    """D1: 高値・安値の切り上げ構造の崩れ。"""
    highs = swing_high_indices(bars)
    if len(highs) < 2:
        return Condition.UNAVAILABLE
    latest = bars[highs[-1]].high
    previous = bars[highs[-2]].high
    return _condition_from_bool(latest < previous)


def _assess_d2(bars: Sequence[DailyBar]) -> Condition:
    """D2: 直近スイング安値の割れ。"""
    lows = swing_low_indices(bars)
    if not lows:
        return Condition.UNAVAILABLE
    swing_low = bars[lows[-1]].low
    return _condition_from_bool(bars[-1].close < swing_low)


def _assess_d3(bars: Sequence[DailyBar]) -> Condition:
    """D3: 重要支持線の割れ。"""
    support = important_support(bars)
    if support is None:
        return Condition.UNAVAILABLE
    return _condition_from_bool(bars[-1].close < support)


def _assess_d6(bars: Sequence[DailyBar]) -> Condition:
    """D6: 下落日の出来高増加（直近20本。前日比0・出来高欠損の日は除外）。"""
    window = bars[-20:]
    start = len(bars) - len(window)
    up_volumes: list[int] = []
    down_volumes: list[int] = []
    for offset, bar in enumerate(window):
        idx = start + offset
        prev_close = bars[idx - 1].close
        change = bar.close - prev_close
        if change == 0 or bar.volume is None:
            continue
        if change > 0:
            up_volumes.append(bar.volume)
        else:
            down_volumes.append(bar.volume)
    if not up_volumes and not down_volumes:
        return Condition.UNAVAILABLE
    if not up_volumes:
        return Condition.MET  # 上昇日が0本なら成立
    if not down_volumes:
        return Condition.NOT_MET  # 下落日が0本なら不成立
    up_avg = Fraction(sum(up_volumes), len(up_volumes))
    down_avg = Fraction(sum(down_volumes), len(down_volumes))
    return _condition_from_bool(down_avg >= up_avg * D6_VOLUME_RATIO)


def _assess_d8(closes: Sequence[Fraction]) -> Condition:
    """D8: RSI・MACD の悪化。"""
    rsi = wilder_rsi(closes)
    macd_value = macd(closes)
    if rsi is None or macd_value is None:
        return Condition.UNAVAILABLE
    return _condition_from_bool(rsi < D8_RSI_THRESHOLD and macd_value.line < macd_value.signal)


def _assess_materials(
    bars: Sequence[DailyBar], closes: Sequence[Fraction], rs_1m: Fraction | None
) -> dict[str, Condition]:
    return {
        "D1": _assess_d1(bars),
        "D2": _assess_d2(bars),
        "D3": _assess_d3(bars),
        "D4": _condition_from_bool(closes_below_sma(closes, 50, 5)),
        "D5": _condition_from_bool(closes_below_sma(closes, 20, 5)),
        "D6": _assess_d6(bars),
        "D7": Condition.UNAVAILABLE if rs_1m is None else _condition_from_bool(rs_1m < D7_RS_THRESHOLD),
        "D8": _assess_d8(closes),
    }


def _find_start(bars: Sequence[DailyBar]) -> tuple[int, Fraction]:
    """起点（直近 `SWING_LOOKBACK` 本の最安値。同値なら新しいほう）。"""
    n = len(bars)
    window_start = max(0, n - SWING_LOOKBACK)
    best_idx = window_start
    best_low = bars[window_start].low
    for i in range(window_start, n):
        low = bars[i].low
        if low <= best_low:  # 同値なら新しいほう（後の i で上書き）
            best_low = low
            best_idx = i
    return best_idx, best_low


def _assess_upward_stage(
    *,
    closes: Sequence[Fraction],
    weeks_since_start: int,
    gain_from_start: Fraction,
    overheat: Fraction | None,
    sma50: Fraction | None,
    rs_1m: Fraction | None,
) -> tuple[TrendStage | None, tuple[str, ...]]:
    """上昇側6段（MVP では表示だけ。9-2章）。"""
    close_gt_sma50 = (closes[-1] > sma50) if sma50 is not None else None
    rsi = wilder_rsi(closes)
    sma50_prior: Fraction | None = None
    if len(closes) >= 50 + SMA50_PRIOR_LOOKBACK:
        sma50_prior = simple_moving_average(closes[: len(closes) - SMA50_PRIOR_LOOKBACK], 50)
    sma50_higher = (sma50 > sma50_prior) if (sma50 is not None and sma50_prior is not None) else None

    gain_ge_60 = gain_from_start >= EXTENDED_GAIN_THRESHOLD
    overheat_ge_20 = (overheat >= EXTENDED_OVERHEAT_THRESHOLD) if overheat is not None else None
    rsi_ge_70 = (rsi >= EXTENDED_RSI_THRESHOLD) if rsi is not None else None
    extended_state = _kleene_or(gain_ge_60, _kleene_and(overheat_ge_20, rsi_ge_70))
    if extended_state is True:
        return TrendStage.EXTENDED, ()
    if extended_state is None:
        missing = [name for name, value in (("overheat", overheat), ("RSI14", rsi)) if value is None]
        return None, tuple(missing)

    weeks_ge_8 = weeks_since_start >= CONFIRMED_WEEKS_THRESHOLD
    gain_ge_30 = gain_from_start >= CONFIRMED_GAIN_THRESHOLD
    confirmed_state = _kleene_and(close_gt_sma50, weeks_ge_8 or gain_ge_30)
    if confirmed_state is True:
        return TrendStage.CONFIRMED, ()
    if confirmed_state is None:
        return None, ("SMA50",)

    gain_in_range = EARLY_GAIN_LOWER <= gain_from_start < EARLY_GAIN_UPPER
    weeks_lt_8 = weeks_since_start < EARLY_WEEKS_THRESHOLD
    rs1m_gt0 = (rs_1m > 0) if rs_1m is not None else None

    early_strong_state = _kleene_and(
        _kleene_and(_kleene_and(close_gt_sma50, gain_in_range and weeks_lt_8), rs1m_gt0),
        sma50_higher,
    )
    if early_strong_state is True:
        return TrendStage.EARLY_STRONG, ()
    if early_strong_state is None:
        missing = [
            name
            for name, value in (
                ("SMA50", close_gt_sma50),
                ("rs_1m", rs1m_gt0),
                ("sma50_prior20", sma50_higher),
            )
            if value is None
        ]
        return None, tuple(missing)

    early_state = _kleene_and(close_gt_sma50, gain_in_range and weeks_lt_8)
    if early_state is True:
        return TrendStage.EARLY, ()
    if early_state is None:
        return None, ("SMA50",)

    early_candidate_state = _kleene_and(close_gt_sma50, gain_from_start < EARLY_GAIN_LOWER)
    if early_candidate_state is True:
        return TrendStage.EARLY_CANDIDATE, ()
    if early_candidate_state is None:
        return None, ("SMA50",)

    return TrendStage.PRE_BREAKOUT, ()


def assess_trend_stage(bars: Sequence[DailyBar], *, rs_1m: Fraction | None) -> TrendAssessment:
    """Trend Stage 8段を判定する（9-2章）。"""
    n = len(bars)
    if n < REQUIRED_BARS:
        return TrendAssessment(
            stage=None,
            materials=dict.fromkeys(_D_CODES, Condition.UNAVAILABLE),
            long_trend_collapse=None,
            start_date=None,
            weeks_since_start=None,
            gain_from_start=None,
            overheat=None,
            missing=(f"本数不足（{REQUIRED_BARS}本必要。現在{n}本）",),
        )

    closes = [bar.close for bar in bars]
    materials = _assess_materials(bars, closes, rs_1m)
    met_count = sum(1 for c in materials.values() if c is Condition.MET)
    unavailable_count = sum(1 for c in materials.values() if c is Condition.UNAVAILABLE)

    ltc = long_trend_collapse(closes)
    branch2 = _trend_broken_material_branch(materials, met_count, unavailable_count)
    broken_state = _kleene_or(ltc, branch2)

    start_idx, start_low = _find_start(bars)
    start_date = bars[start_idx].bar_date
    weeks_since_start = (n - 1 - start_idx) // 5
    gain_from_start = closes[-1] / start_low - 1
    sma50 = simple_moving_average(closes, 50)
    overheat = (closes[-1] / sma50 - 1) if sma50 is not None else None

    def _build(stage: TrendStage | None, missing: tuple[str, ...]) -> TrendAssessment:
        return TrendAssessment(
            stage=stage,
            materials=materials,
            long_trend_collapse=ltc,
            start_date=start_date,
            weeks_since_start=weeks_since_start,
            gain_from_start=gain_from_start,
            overheat=overheat,
            missing=missing,
        )

    if broken_state is True:
        return _build(TrendStage.TREND_BROKEN, ())
    if broken_state is None:
        missing = _unavailable_material_codes(materials)
        if ltc is None:
            missing = (*missing, "long_trend_collapse")
        return _build(None, missing)

    weakening_state = _met_count_state(TREND_WEAKENING_MATERIAL_COUNT, met_count, unavailable_count)
    if weakening_state is True:
        return _build(TrendStage.TREND_WEAKENING, ())
    if weakening_state is None:
        return _build(None, _unavailable_material_codes(materials))

    stage, missing = _assess_upward_stage(
        closes=closes,
        weeks_since_start=weeks_since_start,
        gain_from_start=gain_from_start,
        overheat=overheat,
        sma50=sma50,
        rs_1m=rs_1m,
    )
    return _build(stage, missing)
