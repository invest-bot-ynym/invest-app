"""Rotation Score / Multibagger Score（設計 7-2章〜7-5章・3-1章）。

7-5章が丸める場所を定めている。順序を守ること:

1. Base Score（5軸の線形加重和） — **丸めない**
2. Risk 減点を足す（6-2章 `Base Score + signed_penalty`） — **丸めない**
3. 0〜100 へ丸め込む（7-4章） — **丸めない**
4. 最終スコアを整数へ四捨五入（7-5章）

⚠ Base Score と Risk 減点値を別々に残す（7-4章）。
丸めた後の値だけでは、なぜその点になったかを説明できない。
"""

from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction

from src.scoring.axis_score import AxisScore
from src.scoring.base_score import BaseScore, compose_base_score
from src.scoring.red_flags import (
    RED_FLAG_PENALTIES,
    RISK_LIMIT,
    SUPPRESSED_KINDS,
    RedFlagKind,
    applicable_kinds,
)
from src.scoring.risk import RiskDeduction
from src.scoring.rounding import clamp_to_score_range, round_half_up
from src.scoring.strategy_spec import ScoreKind, ScoreStatus


@dataclass(frozen=True)
class StrategyScore:
    """Rotation / Multibagger Score の結果。

    ⚠ 4段すべてを残す（7-5章「丸め前の値も保存する」）。
    `clamped` は 0〜100 へ丸め込んだ後・整数化する前の値。
    """

    base: BaseScore
    risk: RiskDeduction
    clamped: Fraction | None
    final: int | None


def compute_strategy_score(
    axes: Sequence[AxisScore], *, score_kind: ScoreKind, risk: RiskDeduction
) -> StrategyScore:
    """5軸と Risk 減点から戦略スコアを作る。"""
    if score_kind is ScoreKind.RADAR:
        raise ValueError(
            "Radar Score は戦略スコアではない。radar_score.compute_radar_score を使う（7-1章）"
        )

    # Risk の中身が、このスコア種別の適用範囲で作られたものかを確かめる。
    # ⚠ 種別がどこかに現れるだけでは足りない。同じ種別が2つのタプルに
    # 入っていても集合和では気づけないので、並べてから重複を見る。
    expected = applicable_kinds(score_kind)
    listed = [
        *risk.applied,
        *risk.not_triggered,
        *risk.undetermined,
        *risk.not_assessed,
        *risk.suppressed,
    ]
    if len(listed) != len(set(listed)):
        raise ValueError(
            f"{score_kind.value}: Risk 減点の種別が重複している: "
            f"{sorted(k.value for k in listed)}"
        )
    if set(listed) != expected:
        raise ValueError(
            f"{score_kind.value}: Risk 減点の種別が食い違っている"
            f"（期待: {sorted(k.value for k in expected)} / "
            f"受け取った: {sorted(k.value for k in set(listed))}）"
        )

    # ⚠ 種別がそろっているだけでは足りない。各タプルには意味上入れてよい種別が
    # 決まっており、そこを検査しないと減点を迂回できる。
    # 例: COMMON_EQUITY_NEGATIVE を applied ではなく suppressed へ置くと、
    # applied が空になって total=0 が導かれ、-20 の減点が消える。
    stray_suppressed = set(risk.suppressed) - SUPPRESSED_KINDS
    if stray_suppressed:
        raise ValueError(
            f"{score_kind.value}: 初版非発動でない Red Flag が suppressed に入っている"
            f"（6-3-2章）: {sorted(k.value for k in stray_suppressed)}"
        )
    stray_applied = set(risk.applied) & SUPPRESSED_KINDS
    if stray_applied:
        raise ValueError(
            f"{score_kind.value}: 初版非発動の Red Flag が applied に入っている"
            f"（6-3-2章）: {sorted(k.value for k in stray_applied)}"
        )
    stray_not_assessed = set(risk.not_assessed) - {
        RedFlagKind.MULTIBAGGER_THESIS_BROKEN
    }
    if stray_not_assessed:
        raise ValueError(
            f"{score_kind.value}: 未設定を取りうるのは Thesis Status だけ"
            f"（6-5-1章）: {sorted(k.value for k in stray_not_assessed)}"
        )
    stray_review = set(risk.needs_review) - set(risk.undetermined)
    if stray_review:
        raise ValueError(
            f"{score_kind.value}: 要確認は判定不能の部分集合でなければならない"
            f"（6-3-2章）: {sorted(k.value for k in stray_review)}"
        )

    # ⚠ total を信用せず、applied から導き直して照合する（6-1章）。
    # 範囲だけ見ると、applied に成立分があるのに total=0 という値を
    # 受け付けてしまい、必要な減点が黙って消える。
    expected_total = max(
        sum(RED_FLAG_PENALTIES[k] for k in risk.applied), RISK_LIMIT
    )
    if risk.total != expected_total:
        raise ValueError(
            f"{score_kind.value}: Risk 減点が applied と整合しない（6-1章）。"
            f"applied から導かれる値: {expected_total} / "
            f"受け取った値: {risk.total}"
        )

    base = compose_base_score(axes, score_kind=score_kind)
    if base.status is not ScoreStatus.SCORED or base.value is None:
        # ⚠ Risk 減点だけを先に当てない。軸が欠けたら算出しない（3-1章）。
        return StrategyScore(base=base, risk=risk, clamped=None, final=None)

    clamped = clamp_to_score_range(base.value + risk.total)
    return StrategyScore(
        base=base, risk=risk, clamped=clamped, final=round_half_up(clamped)
    )
