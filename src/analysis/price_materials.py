"""株価の材料（1 銘柄の日足と指数の日足だけから出る値）。

設計 4 章・5-1（docs/specs/2026-12-20-analysis-rebuild-design.md）。
先頭の import は標準ライブラリと `src.analysis` だけ（Pyodide でも動く）。数は Fraction。
日足は日付の昇順の (日付, 終値)。足が足りないときは None。
"""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence
from datetime import date
from fractions import Fraction

from src.analysis.judgement import Check, Verdict

Bar = tuple[date, Fraction]
Bars = Sequence[Bar]


def distance_from_high(closes: Bars, *, window: int = 252) -> Fraction | None:
    """終値 ÷ 直近 window 取引日の終値の最大 − 1。足が window 本に満たなければ None。"""
    if len(closes) < window:
        return None
    recent = closes[-window:]
    high = max(c for _, c in recent)
    if high <= 0:
        return None
    return closes[-1][1] / high - 1


def rise_from_low(closes: Bars, *, window: int = 252) -> Fraction | None:
    """終値 ÷ 直近 window 取引日の終値の最小 − 1。足が window 本に満たなければ None。"""
    if len(closes) < window:
        return None
    low = min(c for _, c in closes[-window:])
    return None if low <= 0 else closes[-1][1] / low - 1


def _close_on(bars: Bars, day: date) -> Fraction | None:
    for d, c in bars:
        if d == day:
            return c
    return None


def excess_return(
    stock: Bars, index: Bars, *, start_back: int = 126, end_back: int = 21
) -> Fraction | None:
    """start_back 取引日前から end_back 取引日前までの上昇率 − 同じ期間の指数の上昇率。

    始まりと終わりの日は銘柄の足で数え、指数にその日の足が無ければ None。
    """
    if len(stock) < start_back + 1:
        return None
    start_day, start_close = stock[-1 - start_back]
    end_day, end_close = stock[-1 - end_back]
    index_start = _close_on(index, start_day)
    index_end = _close_on(index, end_day)
    if start_close <= 0 or index_start is None or index_end is None or index_start <= 0:
        return None
    return (end_close / start_close - 1) - (index_end / index_start - 1)


def overextension(closes: Bars) -> tuple[Fraction, Fraction, Fraction] | None:
    """(終値 ÷ 50 日移動平均 − 1, 直近 21 取引日の上昇率, 直近 5 取引日の上昇率)。足が 50 本に満たなければ None。"""
    if len(closes) < 50:
        return None
    last = closes[-1][1]
    average = sum((c for _, c in closes[-50:]), Fraction(0)) / 50
    month_ago, week_ago = closes[-1 - 21][1], closes[-1 - 5][1]
    if average <= 0 or month_ago <= 0 or week_ago <= 0:
        return None
    return last / average - 1, last / month_ago - 1, last / week_ago - 1


SURGE_BARS = 126  # 過去半年の急騰を見る足の本数（105 日ぶんの、21 取引日の上昇率）


def recent_surge(closes: Bars) -> tuple[Fraction, Fraction] | None:
    """過去半年の間の (21 取引日の上昇率の最大, 5 取引日の上昇率の最大)。足が 126 本に満たなければ None。

    どちらも、上昇の終わりの日を直近 105 取引日の中で動かして、いちばん大きいものを取る。
    """
    if len(closes) < SURGE_BARS or any(close <= 0 for _, close in closes[-SURGE_BARS:]):
        return None
    values = [close for _, close in closes[-SURGE_BARS:]]
    ends = range(21, SURGE_BARS)
    return (
        max(values[i] / values[i - 21] for i in ends) - 1,
        max(values[i] / values[i - 5] for i in ends) - 1,
    )


MOVE_BARS = 21  # ふつうの 1 日の値動きを見る足の本数（20 日ぶんの上げ下げ）


def average_daily_move(closes: Bars) -> Fraction | None:
    """直近 20 取引日の、前の日の終値からの上げ下げの幅（向きは見ない）の平均。足が 21 本に満たなければ None。"""
    values = [close for _, close in closes[-MOVE_BARS:]]
    if len(values) < MOVE_BARS or any(value <= 0 for value in values):
        return None
    moves = [abs(now / before - 1) for before, now in zip(values, values[1:], strict=False)]
    return sum(moves, Fraction(0)) / len(moves)


def split_ratios(adjusted: Bars, raw: Bars) -> dict[date, Fraction]:
    """両方に足がある日の「調整なしの終値 ÷ 分割だけ調整した終値」（設計 5-1）。"""
    raw_by_day = dict(raw)
    result: dict[date, Fraction] = {}
    for day, adj in adjusted:
        value = raw_by_day.get(day)
        if value is not None and adj > 0:
            result[day] = value / adj
    return result


def to_eval_basis(value: Fraction, *, ratio_at_value: Fraction, ratio_at_eval: Fraction) -> Fraction:
    """値の日 D の値を判定の日 E の基準に直す。値 ×（E の比率 ÷ D の比率）。"""
    return value * ratio_at_eval / ratio_at_value


def high_since(closes: Bars, *, since: date, floor: Fraction) -> tuple[date, Fraction] | None:
    """since の翌取引日からの終値の最大と floor の高いほう（日付つき）。

    floor のほうが高い（または since の後の足が無い）ときの日付は since。
    日足が空なら None。
    """
    if not closes:
        return None
    best: tuple[date, Fraction] = (since, floor)
    for day, close in closes:
        if day > since and close > best[1]:
            best = (day, close)
    return best


def drawdown_from_high(closes: Bars, *, since: date, floor: Fraction) -> Fraction | None:
    """最後の終値 ÷ 買ってからの高値 − 1。最後の足が since より前なら None（買う前の終値を比べない。同じ日は出す）。"""
    high = high_since(closes, since=since, floor=floor)
    if high is None or high[1] <= 0 or closes[-1][0] < since:
        return None
    return closes[-1][1] / high[1] - 1


def return_since(closes: Bars, *, start: date, start_value: Fraction) -> Fraction | None:
    """最後の終値 ÷ start_value − 1。最後の足が start より前なら None（同じ日は出す）。"""
    if not closes or start_value <= 0 or closes[-1][0] < start:
        return None
    return closes[-1][1] / start_value - 1


def excess_since(
    stock: Bars, index: Bars, *, start: date, start_value: Fraction
) -> Fraction | None:
    """買ってからの上昇率 − 指数の上昇率（指数は start の終値を起点、銘柄の最後の足の日の終値を終わりにする）。

    指数に始まりか終わりの日の足が無ければ None（違う期間の上昇率を引かない）。
    """
    stock_return = return_since(stock, start=start, start_value=start_value)
    index_start = _close_on(index, start)
    index_end = _close_on(index, stock[-1][0]) if stock else None
    if stock_return is None or index_start is None or index_start <= 0 or index_end is None:
        return None
    return stock_return - (index_end / index_start - 1)


def core_total_return(
    total: Bars, splits: Bars, *, buy_date: date, buy_price: Fraction
) -> Fraction | None:
    """（配当込みの上昇率 + 1）×（買った日の分割だけ調整の終値 ÷ 換算した買値）− 1。

    配当込みの上昇率は、買った日の配当込みの終値を起点にする（設計 4 章の注）。
    """
    total_start = _close_on(total, buy_date)
    split_start = _close_on(splits, buy_date)
    if not total or total_start is None or split_start is None or total_start <= 0 or buy_price <= 0:
        return None
    return (total[-1][1] / total_start) * (split_start / buy_price) - 1


def market_cap(close: Fraction, shares: Fraction) -> Fraction:
    return close * shares


# 相場の急反発（設計 5-3。固定の運用値で、試していない）
REBOUND_FALL = Fraction(15, 100)
REBOUND_RISE = Fraction(10, 100)
REBOUND_WINDOW = 252


def rebound_state(closes: Bars) -> Check:
    """指数が大きく下げた後、最安値から戻している途中か（強さの信号が外れやすい時期）。

    直近 252 本の高値から 15% 以上下げた日を始まりとし、その後の最安値から 10% 以上戻した日から、
    高値を更新する日か、最安値を更新する日までが MET。最安値を更新したら戻りを数え直す。
    足が 252 本に満たなければ UNKNOWN。渡した足より前の下げは見えない。
    """
    if len(closes) < REBOUND_WINDOW:
        return Check(Verdict.UNKNOWN, "指数の株価")
    values = [close for _, close in closes]
    low: Fraction | None = None  # 下げが始まってからの最安値（始まっていなければ None）
    rebounding = False
    # 直近の高値になりうる足の番号（値は大きい順）。先頭がいつも、その日までの 252 本の最大
    # （日ごとに 252 本の最大を取り直すと、端末の候補の画面で目立って遅い）
    peaks: deque[int] = deque()
    for i, close in enumerate(values):
        while peaks and values[peaks[-1]] <= close:
            peaks.pop()
        peaks.append(i)
        if peaks[0] <= i - REBOUND_WINDOW:
            peaks.popleft()
        high = values[peaks[0]]
        if low is None:
            if close <= high * (1 - REBOUND_FALL):
                low = close
        elif close >= high:
            low, rebounding = None, False
        elif close < low:
            low, rebounding = close, False
        elif close >= low * (1 + REBOUND_RISE):
            rebounding = True
    return Check(Verdict.MET if rebounding else Verdict.UNMET)
