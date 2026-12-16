"""スコア種別と、スコアごとの軸ウェイト（設計 7-1章・7-2章・7-3章）。

⚠ 合成方式は**線形加重和**（7章冒頭「5軸の合成方式は線形加重和を維持する」）。
⚠ 全指標を一列に並べる「1指標 = 同じウェイト」のフラット合成は禁止（7章冒頭）。
寄与は「軸内部ウェイト」と「戦略内の軸ウェイト」の2段で決まる。
"""

from collections.abc import Mapping
from enum import StrEnum
from fractions import Fraction

from src.scoring.metric_spec import Axis


class ScoreKind(StrEnum):
    """3つのスコア（設計 2-2章）。

    ⚠ RADAR は戦略ではなく第1段フィルター。Red Flag を使わない（7-1章）。
    ⚠ ROTATION / MULTIBAGGER の文字列は src/domain/types.py の
    SatelliteStrategy と同じ値にしてある（監督裁定7）。
    src/domain は import しない（src/scoring は標準ライブラリのみ）。
    """

    RADAR = "radar"
    ROTATION = "rotation"
    MULTIBAGGER = "multibagger"


class ScoreStatus(StrEnum):
    """スコア1本の状態。

    ⚠ 4つを1つへ畳まない。`? データ不足`（DATA_INSUFFICIENT）と
    取得失敗（NOT_ACQUIRED）と `model_out_of_scope` は正本上**別状態**
    （3-2章・4-7-3章。AxisScore が理由を3タプルに分けているのと同じ理由）。
    """

    SCORED = "scored"
    DATA_INSUFFICIENT = "data_insufficient"
    NOT_ACQUIRED = "not_acquired"
    MODEL_OUT_OF_SCOPE = "model_out_of_scope"


# 設計 7-1章（Radar）・7-2章（Rotation）・7-3章（Multibagger）の表そのまま。
# 変更するときは必ず正本を先に直す。各スコアの合計はちょうど 1 になること。
AXIS_WEIGHTS: Mapping[ScoreKind, Mapping[Axis, Fraction]] = {
    ScoreKind.RADAR: {
        Axis.GROWTH: Fraction(40, 100),
        Axis.PROFITABILITY: Fraction(35, 100),
        Axis.SOUNDNESS: Fraction(25, 100),
    },
    ScoreKind.ROTATION: {
        Axis.GROWTH: Fraction(20, 100),
        Axis.PROFITABILITY: Fraction(15, 100),
        Axis.SOUNDNESS: Fraction(10, 100),
        Axis.VALUATION: Fraction(20, 100),
        Axis.TECHNICAL: Fraction(35, 100),
    },
    ScoreKind.MULTIBAGGER: {
        Axis.GROWTH: Fraction(35, 100),
        Axis.PROFITABILITY: Fraction(25, 100),
        Axis.SOUNDNESS: Fraction(20, 100),
        Axis.VALUATION: Fraction(15, 100),
        Axis.TECHNICAL: Fraction(5, 100),
    },
}


def required_axes(score_kind: ScoreKind) -> frozenset[Axis]:
    """そのスコアが必須とする軸（3-1章の5軸 / 7-1-2章の3軸）。

    ⚠ 1軸でも欠ければスコアを出さない。代入も再配分もしない。
    """
    weights = AXIS_WEIGHTS.get(score_kind)
    if weights is None:
        raise ValueError(f"未知のスコア種別: {score_kind!r}")
    return frozenset(weights)
