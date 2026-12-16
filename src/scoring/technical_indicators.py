"""テクニカル指標の原値（設計 4-6章・4-6-2章。Phase 3c-3）。

⚠ ここで出すのは 0〜100 へ変換する前の「原値」だけ。変換点（アンカー）と
Trend・Volume 要素の組み立て方は 10-17章で決め、3c-5 が実装する。
⚠ 値は Fraction で持ち、丸めない。平滑化方式と初期化方法を実装ごとに変えると、
同じ終値系列から違う値が出て前回比が意味を失う（4-6章）。
"""

from calendar import monthrange
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from fractions import Fraction

RSI_PERIOD = 14
MACD_FAST = 12
MACD_SLOW = 26
MACD_SIGNAL = 9
# 正本 4-6章の下限。RSI は 14変化＝15本。
# ⚠ MACD の Signal は算法上 26 + 9 - 1 = 34本で出るが、正本の 35本を下限にする（計画 T7）
RSI_MIN_CLOSES = RSI_PERIOD + 1
MACD_MIN_CLOSES = MACD_SLOW + MACD_SIGNAL

RS_MONTHS = (1, 3, 6, 12)
# ROTATION 向けの期間統合（4-6-2章）。合計 100%
RS_ROTATION_WEIGHTS: Mapping[int, Fraction] = {
    1: Fraction(15, 100),
    3: Fraction(35, 100),
    6: Fraction(30, 100),
    12: Fraction(20, 100),
}


def simple_moving_average(values: Sequence[Fraction], period: int) -> Fraction | None:
    """直近 period 本の単純平均。本数が足りなければ None。"""
    if period <= 0:
        raise ValueError(f"period は正の整数であること（受け取った値: {period}）")
    if len(values) < period:
        return None
    return sum(values[-period:], Fraction(0)) / period


def wilder_rsi(closes: Sequence[Fraction]) -> Fraction | None:
    """14営業日の RSI（Wilder の平滑化。4-6章）。

    上げ幅・下げ幅の初期値は最初の14変化の単純平均、以降は
    `平均 = (前の平均 * 13 + 今回) / 14` で更新する。

    None: 終値が15本未満／上げ幅・下げ幅がともに 0（値動きが無い。計画 T6）。
    """
    if len(closes) < RSI_MIN_CLOSES:
        return None
    changes = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains = [max(c, Fraction(0)) for c in changes]
    losses = [max(-c, Fraction(0)) for c in changes]
    avg_gain = sum(gains[:RSI_PERIOD], Fraction(0)) / RSI_PERIOD
    avg_loss = sum(losses[:RSI_PERIOD], Fraction(0)) / RSI_PERIOD
    for gain, loss in zip(gains[RSI_PERIOD:], losses[RSI_PERIOD:], strict=True):
        avg_gain = (avg_gain * (RSI_PERIOD - 1) + gain) / RSI_PERIOD
        avg_loss = (avg_loss * (RSI_PERIOD - 1) + loss) / RSI_PERIOD
    if avg_gain == 0 and avg_loss == 0:
        return None
    if avg_loss == 0:
        return Fraction(100)
    return 100 - Fraction(100) / (1 + avg_gain / avg_loss)


def _ema_series(values: Sequence[Fraction], period: int) -> list[Fraction]:
    """values[period-1] 以降の各時点の EMA（4-6章）。

    初期値は最初の period 本の単純平均。戻り値の i 番目は values[period-1+i] の時点。
    呼び出し側が len(values) >= period を保証する。
    """
    alpha = Fraction(2, period + 1)
    ema = sum(values[:period], Fraction(0)) / period
    out = [ema]
    for value in values[period:]:
        ema = ema + alpha * (value - ema)
        out.append(ema)
    return out


@dataclass(frozen=True)
class Macd:
    """評価日の MACD（4-6章）。単位は値動き用の系列の価格（ドル）。

    ⚠ 価格の水準で大きさが変わる。銘柄間で比べられる形への変換は 10-17章（3c-5）。
    """

    line: Fraction  # 12日 EMA − 26日 EMA
    signal: Fraction  # MACD 線の 9日 EMA
    histogram: Fraction  # line − signal


def macd(closes: Sequence[Fraction]) -> Macd | None:
    """12・26・9 の MACD。終値が35本未満なら None（計画 T7）。"""
    if len(closes) < MACD_MIN_CLOSES:
        return None
    fast = _ema_series(closes, MACD_FAST)  # fast[i] は closes[11 + i]
    slow = _ema_series(closes, MACD_SLOW)  # slow[j] は closes[25 + j]
    offset = MACD_SLOW - MACD_FAST
    lines = [fast[offset + j] - slow[j] for j in range(len(slow))]
    signals = _ema_series(lines, MACD_SIGNAL)
    return Macd(line=lines[-1], signal=signals[-1], histogram=lines[-1] - signals[-1])


def average_volume(volumes: Sequence[int | None], period: int) -> Fraction | None:
    """直近 period 本の平均出来高。本数不足・窓の中に NULL があれば None（計画 T9）。"""
    if period <= 0:
        raise ValueError(f"period は正の整数であること（受け取った値: {period}）")
    if len(volumes) < period:
        return None
    window = volumes[-period:]
    if any(v is None for v in window):
        return None
    return Fraction(sum(v for v in window if v is not None), period)


def months_before(day: date, months: int) -> date:
    """day の months か月前の同じ日。その月に同じ日が無ければ月末（4-6-2章）。"""
    total = day.year * 12 + (day.month - 1) - months
    year, month_index = divmod(total, 12)
    month = month_index + 1
    return date(year, month, min(day.day, monthrange(year, month)[1]))


def rs_start_date(
    evaluation_date: date, months: int, trading_days: Sequence[date]
) -> date | None:
    """Relative Strength の起点の営業日（4-6-2章・計画 T4）。

    評価日の months か月前の同じ日以前で、最も新しい営業日。
    取得した履歴より前に落ちるなら None（取れた日で代用しない）。
    """
    target = months_before(evaluation_date, months)
    candidates = [d for d in trading_days if d <= target]
    return max(candidates) if candidates else None


def relative_strength_pp(
    stock_start: Fraction,
    stock_end: Fraction,
    bench_start: Fraction,
    bench_end: Fraction,
) -> Fraction:
    """その期間の RS 原値 = 銘柄の Total Return − SPY の Total Return（ポイント。4-6-2章）。

    ⚠ 比率や対数差分にしない（単純な差分）。価格は `all`（配当込み）の系列を渡すこと。
    """
    if stock_start <= 0 or bench_start <= 0:
        raise ValueError("起点の価格は正であること")
    stock_return = (stock_end / stock_start - 1) * 100
    bench_return = (bench_end / bench_start - 1) * 100
    return stock_return - bench_return


def integrate_rs_rotation(by_months: Mapping[int, Fraction | None]) -> Fraction | None:
    """ROTATION 向けの期間統合（4-6-2章）。1期間でも欠ければ None（再配分しない）。"""
    if set(by_months) != set(RS_MONTHS):
        raise ValueError(
            f"期間は {RS_MONTHS} をちょうど渡すこと（受け取った期間: {sorted(by_months)}）"
        )
    total = Fraction(0)
    for months in RS_MONTHS:
        value = by_months[months]
        if value is None:
            return None
        total += RS_ROTATION_WEIGHTS[months] * value
    return total
