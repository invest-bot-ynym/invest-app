"""売買の成績の計算（設計 5-4・7-2。作り直し② C 部 Task 10）。

rotation の売買ごとの %・手数料と税を仮定した値・勝ち負け・ブレーキと、配当の手取りの利回り。
先頭の import は標準ライブラリと `src.analysis` だけ（Pyodide でも動く）。数は Fraction。
値が分からない売買の % は None のまま渡す（0% に読み替えない）。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from fractions import Fraction

from src.analysis.judgement import Check, Verdict

# ブレーキが見る直近の売買の数と、判定に要る最小の数（設計 5-4。固定の運用値）
BRAKE_TRADES = 5
MIN_BRAKE_TRADES = 3
BRAKE_TOO_FEW = "売買が 3 回に満たない"
BRAKE_NO_DATA = "売買か VTI の値が足りない"


@dataclass(frozen=True)
class RotationTrade:
    """rotation に入ってから出るまでの 1 区間。値は 1 株あたりで、終わりの日の株数の基準。"""

    symbol: str
    start: date | None
    end: date
    start_value: Fraction | None
    end_value: Fraction | None


@dataclass(frozen=True)
class WinLoss:
    wins: int
    losses: int
    average_win: Fraction | None
    average_loss: Fraction | None
    losing_streak: int  # いちばん新しい売買から続いている負けの数


def trade_return(trade: RotationTrade) -> Fraction | None:
    """終わりの値 ÷ 始まりの値 − 1。どちらかが無ければ None（データ不足）。"""
    if trade.start_value is None or trade.end_value is None or trade.start_value <= 0:
        return None
    return trade.end_value / trade.start_value - 1


def after_costs(ret: Fraction, *, one_way_cost: Fraction, gain_tax: Fraction) -> Fraction:
    """往復の手数料を引き、残りがプラスなら税を引く（1 回ごとの売買で仮定した値）。"""
    net = ret - 2 * one_way_cost
    return net * (1 - gain_tax) if net > 0 else net


def compound(returns: Sequence[Fraction]) -> Fraction:
    """全額を次の売買に入れ直したと仮定した積み上げ（買っていない期間は 0%）。"""
    total = Fraction(1)
    for ret in returns:
        total *= 1 + ret
    return total - 1


def known(values: Sequence[Fraction | None]) -> list[Fraction] | None:
    """すべて分かっていればその並び、1 つでも None なら None。"""
    found = [value for value in values if value is not None]
    return found if len(found) == len(values) else None


def brake(trades: Sequence[RotationTrade], vti_returns: Sequence[Fraction | None]) -> Check:
    """直近 5 回（3〜4 回なら全部）の積み上げが、同じ区間の VTI を下回っているか。

    `trades` は終わった順、`vti_returns` は同じ並びの、同じ区間の VTI の %。MET が「負けている」。
    """
    if len(trades) != len(vti_returns):
        raise ValueError("売買と VTI の % の数が違う")
    if len(trades) < MIN_BRAKE_TRADES:
        return Check(Verdict.UNKNOWN, BRAKE_TOO_FEW)
    own = known([trade_return(trade) for trade in trades[-BRAKE_TRADES:]])
    index = known(vti_returns[-BRAKE_TRADES:])
    if own is None or index is None:
        return Check(Verdict.UNKNOWN, BRAKE_NO_DATA)
    return Check(Verdict.MET if compound(own) < compound(index) else Verdict.UNMET)


def win_loss(returns: Sequence[Fraction | None]) -> WinLoss:
    """勝ち負けの数と平均。終わった順に渡す。0% と、% の分からない売買（None）はどちらにも数えない。

    続いている負けは、% の分からない売買に当たったら、そこで数えるのを止める。
    """
    wins = [ret for ret in returns if ret is not None and ret > 0]
    losses = [ret for ret in returns if ret is not None and ret < 0]
    streak = 0
    for ret in reversed(returns):
        if ret is None or ret >= 0:
            break
        streak += 1
    return WinLoss(
        wins=len(wins),
        losses=len(losses),
        average_win=sum(wins, Fraction(0)) / len(wins) if wins else None,
        average_loss=sum(losses, Fraction(0)) / len(losses) if losses else None,
        losing_streak=streak,
    )


def net_yield(gross: Fraction, *, us_tax: Fraction, jp_tax: Fraction) -> Fraction:
    """配当の利回りから、米国の税を引き、その残りから国内の税を引いた値（外国税額控除は含めない）。"""
    return gross * (1 - us_tax) * (1 - jp_tax)
