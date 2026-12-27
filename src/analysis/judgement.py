"""3 状態の条件（そろった・そろわない・判定できない）と、並べる値の丸め。

設計 3-2・3-4（docs/specs/2026-12-20-analysis-rebuild-design.md）。
先頭の import は標準ライブラリだけ（Pyodide でも動く）。数は Fraction。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from fractions import Fraction

RANK_LIMIT = 9999


class Verdict(StrEnum):
    MET = "met"
    UNMET = "unmet"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Check:
    verdict: Verdict
    reason: str = ""  # UNKNOWN のとき、足りない入力の名前


def _unknown_reasons(checks: Sequence[Check]) -> str:
    return "、".join(c.reason for c in checks if c.verdict is Verdict.UNKNOWN and c.reason)


def all_of(checks: Sequence[Check]) -> Check:
    """「かつ」。1 つでも UNMET なら UNMET、すべて MET なら MET、それ以外は UNKNOWN。"""
    if not checks:
        return Check(Verdict.UNKNOWN)
    if any(c.verdict is Verdict.UNMET for c in checks):
        return Check(Verdict.UNMET)
    if all(c.verdict is Verdict.MET for c in checks):
        return Check(Verdict.MET)
    return Check(Verdict.UNKNOWN, _unknown_reasons(checks))


def any_of(checks: Sequence[Check]) -> Check:
    """「または」。1 つでも MET なら MET、すべて UNMET なら UNMET、それ以外は UNKNOWN。"""
    if not checks:
        return Check(Verdict.UNKNOWN)
    if any(c.verdict is Verdict.MET for c in checks):
        return Check(Verdict.MET)
    if all(c.verdict is Verdict.UNMET for c in checks):
        return Check(Verdict.UNMET)
    return Check(Verdict.UNKNOWN, _unknown_reasons(checks))


def at_least(value: Fraction | None, threshold: Fraction, *, name: str) -> Check:
    if value is None:
        return Check(Verdict.UNKNOWN, name)
    return Check(Verdict.MET if value >= threshold else Verdict.UNMET)


def at_most(value: Fraction | None, threshold: Fraction, *, name: str) -> Check:
    if value is None:
        return Check(Verdict.UNKNOWN, name)
    return Check(Verdict.MET if value <= threshold else Verdict.UNMET)


def growth(current: Fraction | None, prior: Fraction | None) -> Fraction | None:
    """伸び（current ÷ prior − 1）。前の期が 0 以下、または片方が無いなら None。"""
    if current is None or prior is None or prior <= 0:
        return None
    return current / prior - 1


def ratio(numer: Fraction | None, denom: Fraction | None) -> Fraction | None:
    """比率。分母が 0 以下、または片方が無いなら None。"""
    if numer is None or denom is None or denom <= 0:
        return None
    return numer / denom


def rank_int(value: Fraction, *, step: Fraction) -> int:
    """value ÷ step を 0 から遠い側へ四捨五入した整数を、−9999〜9999 に収める。"""
    scaled = abs(value) / step
    rounded = int(scaled + Fraction(1, 2))  # 正の数なので切り捨て = floor
    signed = -rounded if value < 0 else rounded
    return max(-RANK_LIMIT, min(RANK_LIMIT, signed))
