"""合図の記録をどう進めるか（新しく出す・終わらせる・出し直す）を決める。

設計 9 章の「もう一度出す条件」と、B 部の計画の判断 18。
先頭の import は標準ライブラリと src.analysis だけ（Pyodide でも動く）。数は Fraction。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from fractions import Fraction

from src.analysis.signals import SELL_KINDS, SignalKind, SignalState

# 急落は、判断の時からさらにこれだけ下げたら出し直す
_FURTHER_DROP = Fraction(1, 10)
# 減配は、前の合図の決算期末からこれだけたったら別の出来事
_OTHER_CUT_MONTHS = 12
# 減配は、前年の同じ四半期からの下げ幅が前の合図の時よりこれを超えて大きくなったら別の出来事（端数の丸めは同じとみなす）
_FURTHER_CUT = Fraction(1, 100)


@dataclass(frozen=True)
class LastEvent:
    """同じ run_no・同じ種別の、いちばん新しい合図。"""

    basis_key: str  # 決算期末の YYYY-MM-DD。株価の合図は空
    decision: str | None  # None・"keep"・"sell"
    resolved: bool
    days_since_decision: int | None  # 取引日
    decision_level: Fraction | None
    change: Fraction | None  # 減配の、1 株あたり配当の前年の同じ四半期からの変化率（−1/2 は半減）
    dps: Fraction | None = None  # 減配の、合図を出したときの四半期の 1 株あたり配当


@dataclass(frozen=True)
class Today:
    state: SignalState
    level: Fraction | None = None  # 急落の「終値 ÷ 高値 − 1」
    made_new_high: bool = False
    basis_key: str = ""
    change: Fraction | None = None
    dps: Fraction | None = None


class Step(StrEnum):
    NONE = "none"
    NEW = "new"
    RESOLVE = "resolve"
    RESOLVE_AND_NEW = "resolve_and_new"


def _newer(last: LastEvent, today: Today) -> bool:
    return bool(last.basis_key and today.basis_key) and today.basis_key > last.basis_key


def _month_number(key: str) -> int | None:
    try:
        day = date.fromisoformat(key)
    except ValueError:
        return None
    return day.year * 12 + day.month


def _other_cut(last: LastEvent, today: Today) -> bool:
    """前の減配と別の出来事か。どちらかの決算期末が読めなければ、同じとみなす。

    前年の同じ四半期と比べるので、1 回の減配は最長 4 つの決算で続けて当たる。別の減配とするのは、変化率と
    1 株あたり配当の額の両方が、前の合図の時より下がったときだけ。
    - 変化率だけでは決めない: 前の年の途中で増配していた会社では、同じ減配でも、後の四半期ほど前年からの下げ幅が大きい
    - 額だけでは決めない: 宣言が半年や年 1 回に寄る会社では、四半期ごとの額がもともと違う。分割でも額は小さくなる
    """
    before, now = _month_number(last.basis_key), _month_number(today.basis_key)
    if before is None or now is None:
        return False
    if now - before >= _OTHER_CUT_MONTHS:
        return True
    if last.change is None or today.change is None or today.change >= last.change - _FURTHER_CUT:
        return False
    return last.dps is None or today.dps is None or today.dps < last.dps


def _while_fired(kind: SignalKind, last: LastEvent, today: Today, *, limit: int) -> Step:
    """続いている合図があり、今日も当たったとき。"""
    if kind in SELL_KINDS:
        return Step.NONE
    if kind is SignalKind.DIVIDEND_CUT:
        return Step.RESOLVE_AND_NEW if _other_cut(last, today) else Step.NONE
    if last.decision is None:
        return Step.NONE
    if kind is SignalKind.TIMEOUT:
        days = last.days_since_decision
        again = days is not None and days >= limit
    elif kind is SignalKind.DRAWDOWN:
        again = (
            last.decision_level is not None
            and today.level is not None
            and today.level <= last.decision_level - _FURTHER_DROP
        )
    else:
        again = _newer(last, today)
    return Step.RESOLVE_AND_NEW if again else Step.NONE


def next_step(
    kind: SignalKind, last: LastEvent | None, today: Today, *, limit: int = 0
) -> Step:
    """今日の判定と前の合図から、記録の進め方を決める。limit は時間切れの日数。"""
    if today.state is SignalState.UNKNOWN:
        return Step.NONE
    if last is None or last.resolved:
        if today.state is not SignalState.FIRED:
            return Step.NONE
        # 減配は、続きが終わった後でも、同じ出来事なら出さない
        if (
            kind is SignalKind.DIVIDEND_CUT
            and last is not None
            and not _other_cut(last, today)
        ):
            return Step.NONE
        return Step.NEW
    if today.state is SignalState.FIRED:
        return _while_fired(kind, last, today, limit=limit)
    # 急落は、幅より戻しただけでは終わらせない
    if kind is SignalKind.DRAWDOWN and not today.made_new_high:
        return Step.NONE
    return Step.RESOLVE
