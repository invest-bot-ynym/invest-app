"""判定層: 状態名の判定（設計3章。Phase 3c-6 Task 3）。

R1・R2・R5 の部品出力を決まった判定表（3-2）で組み合わせ、状態名を1つ出す
（重み付き平均にしない）。命令形・行動指示ラベルは出さない（0-3 の裁定1）。
"""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

from src.scoring.rotation_parts import EventRisk, ProtectionStage, TrendHealth
from src.scoring.trend_stage import Condition

# 条件名 → 成立時の理由コード（3-3章。P1 は理由コードを足さない）
_REASON_BY_CONDITION: dict[str, str] = {
    "T1": "TREND_BREAK",
    "P2": "TREND_BREAK",
    "P3": "EVENT_RISK",
}

# 条件名 → UNAVAILABLE のとき並べる部品名（interface コメントの順: PROFIT_PROTECTION / TREND / EVENT_RISK）
_PART_ORDER: tuple[tuple[str, str], ...] = (
    ("P1", "PROFIT_PROTECTION"),
    ("T1", "TREND"),
    ("P2", "TREND"),
    ("P3", "EVENT_RISK"),
)


class RotationState(StrEnum):
    """判定層が出す状態名（3-2章）。命令形にしない。"""

    EXIT_CONDITION_MET = "撤退条件 成立"
    PROTECTION_STRENGTHENED = "利益保護 強化域"
    HOLD_CONDITION_KEPT = "保有条件 維持"
    UNDETERMINED = "判定不能"


@dataclass(frozen=True)
class RotationDecision:
    state: RotationState
    conditions: Mapping[str, Condition]  # "T1" "P1" "P2" "P3"
    reasons: tuple[str, ...]  # 理由コード: TREND_BREAK / EVENT_RISK / DATA_INSUFFICIENT
    unevaluated: tuple[str, ...]  # "PROFIT_PROTECTION" / "TREND" / "EVENT_RISK"


def _condition_from_bool(value: bool | None) -> Condition:
    if value is None:
        return Condition.UNAVAILABLE
    return Condition.MET if value else Condition.NOT_MET


def _unevaluated_parts(conditions: Mapping[str, Condition]) -> tuple[str, ...]:
    parts: list[str] = []
    for name, part in _PART_ORDER:
        if conditions[name] is Condition.UNAVAILABLE and part not in parts:
            parts.append(part)
    return tuple(parts)


def decide(
    r1: ProtectionStage | None, r2: TrendHealth | None, r5: EventRisk | None
) -> RotationDecision:
    """3-2章の判定表で状態名を1つ決める。上の行から順に見て最初に当たった行を出す。"""
    t1 = _condition_from_bool(None if r2 is None else r2 is TrendHealth.BROKEN)
    p1 = _condition_from_bool(None if r1 is None else r1 >= ProtectionStage.ACTIVE_PROTECTION)
    p2 = _condition_from_bool(None if r2 is None else r2 is TrendHealth.WARNING)
    p3 = _condition_from_bool(None if r5 is None else r5 is EventRisk.EARNINGS_RISK)
    conditions: dict[str, Condition] = {"T1": t1, "P1": p1, "P2": p2, "P3": p3}

    if t1 is Condition.MET:
        state = RotationState.EXIT_CONDITION_MET
    elif Condition.MET in (p1, p2, p3):
        state = RotationState.PROTECTION_STRENGTHENED
    elif all(c is Condition.NOT_MET for c in conditions.values()):
        state = RotationState.HOLD_CONDITION_KEPT
    else:
        state = RotationState.UNDETERMINED

    if state is RotationState.UNDETERMINED:
        reasons: tuple[str, ...] = ("DATA_INSUFFICIENT",)
    else:
        reasons = tuple(
            dict.fromkeys(
                _REASON_BY_CONDITION[name]
                for name in ("T1", "P2", "P3")
                if conditions[name] is Condition.MET
            )
        )

    return RotationDecision(
        state=state,
        conditions=conditions,
        reasons=reasons,
        unevaluated=_unevaluated_parts(conditions),
    )
