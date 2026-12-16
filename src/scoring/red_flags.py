"""Red Flag の種別・判定結果・重度（設計 6-1章〜6-5章）。

⚠ **このモジュールは判定しない。** 判定条件そのもの（6-3章の財務5種・
6-4章のテクニカル・6-5章の Thesis）は 3b-4 の範囲外で、判定結果を
`RedFlagAssessment` として受け取る（監督裁定2）。

⚠ **重度は種別から引く固定表にしてある。入力では受け取らない**（監督裁定5）。
入力側が重度を持つと、正本と食い違う値を渡せてしまう。
"""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

from src.scoring.strategy_spec import ScoreKind


class RedFlagKind(StrEnum):
    """Red Flag の種別（設計 6-3章の表・6-4章・6-5章）。"""

    COMMON_EQUITY_NEGATIVE = "common_equity_negative"
    PROFIT_TO_LOSS = "profit_to_loss"
    FCF_NEGATIVE_STREAK = "fcf_negative_streak"
    LIQUIDITY_AND_BURN = "liquidity_and_burn"
    LONG_TERM_DEBT_BURDEN = "long_term_debt_burden"
    ROTATION_TREND_BREAK = "rotation_trend_break"
    MULTIBAGGER_THESIS_BROKEN = "multibagger_thesis_broken"


class RedFlagOutcome(StrEnum):
    """1件の Red Flag の判定結果。

    ⚠ 4つを畳まない。
    - `NOT_TRIGGERED`（不成立）と `UNDETERMINED`（判定不能）は別物
      （3-1章「欠損している Risk を `不成立` として扱わない」・10-9-4章）
    - `NOT_ASSESSED`（Thesis 未設定）は「まだ見ていない」であって
      「壊れていない」ではない（6-5-1章）
    """

    TRIGGERED = "triggered"
    NOT_TRIGGERED = "not_triggered"
    UNDETERMINED = "undetermined"
    NOT_ASSESSED = "not_assessed"


# 設計 6-3章の表（財務5種）・6-4章（−10）・6-5章（BROKEN は −20）そのまま。
# ⚠ 符号付き負で持つ（6-2章「保存値を符号付き -5 / -10 / -20 とする」）。
# 変更するときは必ず正本を先に直す。
RED_FLAG_PENALTIES: Mapping[RedFlagKind, int] = {
    RedFlagKind.COMMON_EQUITY_NEGATIVE: -20,
    RedFlagKind.PROFIT_TO_LOSS: -10,
    RedFlagKind.FCF_NEGATIVE_STREAK: -10,
    RedFlagKind.LIQUIDITY_AND_BURN: -10,
    RedFlagKind.LONG_TERM_DEBT_BURDEN: -10,
    RedFlagKind.ROTATION_TREND_BREAK: -10,
    RedFlagKind.MULTIBAGGER_THESIS_BROKEN: -20,
}

# 1銘柄・1評価時点の Risk 減点の上限（6-1章）。符号付き負。
RISK_LIMIT = -30

# 規則は確定しているが、初版では発動させない Red Flag（6-3-2章・範囲書4章）。
# ⚠ 成立していても減点に入れない。ただし状態は `suppressed` として残す
# （`不成立` へ流すと「成立したが発動させていない」事実が消える）。
SUPPRESSED_KINDS = frozenset({RedFlagKind.LONG_TERM_DEBT_BURDEN})

_FINANCIAL_KINDS = frozenset(
    {
        RedFlagKind.COMMON_EQUITY_NEGATIVE,
        RedFlagKind.PROFIT_TO_LOSS,
        RedFlagKind.FCF_NEGATIVE_STREAK,
        RedFlagKind.LIQUIDITY_AND_BURN,
        RedFlagKind.LONG_TERM_DEBT_BURDEN,
    }
)

# スコアごとに適用する Red Flag（6-4章・6-5章・6-5-1章・7-1章）。
_APPLICABLE: Mapping[ScoreKind, frozenset[RedFlagKind]] = {
    # 7-1章: Radar Score は Red Flag を使わない。
    ScoreKind.RADAR: frozenset(),
    ScoreKind.ROTATION: _FINANCIAL_KINDS | {RedFlagKind.ROTATION_TREND_BREAK},
    ScoreKind.MULTIBAGGER: _FINANCIAL_KINDS | {RedFlagKind.MULTIBAGGER_THESIS_BROKEN},
}


@dataclass(frozen=True)
class RedFlagAssessment:
    """Red Flag 1件の判定結果。重度は持たない（種別から引く）。

    `needs_review` は「判定不能だが、入力そのものが異常だった」印（6-3-2章の
    `LongTermDebtNoncurrent < 0` が該当）。⚠ `判定不能` へ畳まない。
    畳むと「異常値を検出した」事実が消え、要確認一覧に出せなくなる。
    """

    kind: RedFlagKind
    outcome: RedFlagOutcome
    needs_review: bool = False

    def __post_init__(self) -> None:
        if (
            self.outcome is RedFlagOutcome.NOT_ASSESSED
            and self.kind is not RedFlagKind.MULTIBAGGER_THESIS_BROKEN
        ):
            raise ValueError(
                f"未設定を取りうるのは Thesis Status だけ（6-5-1章）。"
                f"受け取った種別: {self.kind.value}"
            )
        if self.needs_review and self.outcome is not RedFlagOutcome.UNDETERMINED:
            raise ValueError(
                f"要確認を立てられるのは判定不能のときだけ（6-3-2章）。"
                f"受け取った判定: {self.outcome.value}"
            )


def applicable_kinds(score_kind: ScoreKind) -> frozenset[RedFlagKind]:
    """そのスコアで適用する Red Flag の種別。"""
    kinds = _APPLICABLE.get(score_kind)
    if kinds is None:
        raise ValueError(f"未知のスコア種別: {score_kind!r}")
    return kinds
