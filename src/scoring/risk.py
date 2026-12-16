"""Risk 減点の集計（設計 10-9-4章・6-1章）。

⚠ **判定できて成立した Red Flag だけで計算する**（10-9-4章）。
⚠ **`不成立` / `判定不能` / `未設定` / `初版非発動` を別々に残す。**
数値上はどれも減点0だが、「データが無いだけ」と「健全と確認できた」は
画面で区別する必要がある（10-9-4章・10-9-5章）。
"""

from collections.abc import Sequence
from dataclasses import dataclass

from src.scoring.red_flags import (
    RED_FLAG_PENALTIES,
    RISK_LIMIT,
    SUPPRESSED_KINDS,
    RedFlagAssessment,
    RedFlagKind,
    RedFlagOutcome,
    applicable_kinds,
)
from src.scoring.strategy_spec import ScoreKind


@dataclass(frozen=True)
class RiskDeduction:
    """1銘柄・1評価時点の Risk 減点。

    `total` は符号付き負で 0 〜 -30（6-1章・6-2章）。
    ⚠ 残りの5タプルは**状態の記録**であり、合計してはいけない。
    `applied` は上限で切られた後も**成立した全件**を残す
    （何が効いたのかを説明できなくなるため）。

    ⚠ この型を直接組み立てて `compute_strategy_score` へ渡すと、
    各タプルの意味上の制約（suppressed は初版非発動のものだけ・
    not_assessed は Thesis だけ）を検査するのは消費側になる。
    消費者を増やすときは、そちらでも同じ検査を通すこと。

    `needs_review` は `undetermined` の部分集合で、入力そのものが異常だった
    ものだけが入る（6-3-2章）。件数を合計に使わない。
    """

    total: int
    applied: tuple[RedFlagKind, ...]
    not_triggered: tuple[RedFlagKind, ...]
    undetermined: tuple[RedFlagKind, ...]
    not_assessed: tuple[RedFlagKind, ...]
    suppressed: tuple[RedFlagKind, ...]
    needs_review: tuple[RedFlagKind, ...] = ()


def aggregate_risk(
    assessments: Sequence[RedFlagAssessment], *, score_kind: ScoreKind
) -> RiskDeduction:
    """Red Flag の判定結果から Risk 減点を作る。

    そのスコアで適用する種別（6-4章・6-5章・7-1章）を**全件そろえて**渡すこと。
    欠けている・余分・重複はすべて `ValueError`。
    """
    if score_kind is ScoreKind.RADAR:
        raise ValueError("Radar Score は Red Flag を使わない（7-1章）")

    expected = applicable_kinds(score_kind)
    got = [a.kind for a in assessments]
    if len(got) != len(set(got)):
        raise ValueError(f"Red Flag の判定結果に重複がある: {got}")
    extra = set(got) - expected
    if extra:
        raise ValueError(
            f"{score_kind.value} へ適用しない種別が混ざっている: "
            f"{sorted(k.value for k in extra)}"
        )
    if set(got) != expected:
        missing = sorted(k.value for k in expected - set(got))
        raise ValueError(
            f"{score_kind.value}: Red Flag の判定結果がそろっていない（不足: {missing}）"
        )

    applied: list[RedFlagKind] = []
    not_triggered: list[RedFlagKind] = []
    undetermined: list[RedFlagKind] = []
    not_assessed: list[RedFlagKind] = []
    suppressed: list[RedFlagKind] = []
    needs_review: list[RedFlagKind] = []

    for assessment in assessments:
        kind = assessment.kind
        match assessment.outcome:
            case RedFlagOutcome.TRIGGERED:
                # 6-3-2章・範囲書4章: 規則は確定しているが初版では発動させない。
                if kind in SUPPRESSED_KINDS:
                    suppressed.append(kind)
                else:
                    applied.append(kind)
            case RedFlagOutcome.NOT_TRIGGERED:
                not_triggered.append(kind)
            case RedFlagOutcome.UNDETERMINED:
                undetermined.append(kind)
            case RedFlagOutcome.NOT_ASSESSED:
                not_assessed.append(kind)
        if assessment.needs_review:
            needs_review.append(kind)

    raw_total = sum(RED_FLAG_PENALTIES[k] for k in applied)
    total = max(raw_total, RISK_LIMIT)

    return RiskDeduction(
        total=total,
        applied=tuple(applied),
        not_triggered=tuple(not_triggered),
        undetermined=tuple(undetermined),
        not_assessed=tuple(not_assessed),
        suppressed=tuple(suppressed),
        needs_review=tuple(needs_review),
    )
