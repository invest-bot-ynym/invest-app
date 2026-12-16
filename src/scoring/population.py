"""相対評価の母集団を作り、Percentile を配る（設計 5-2-1章）。

⚠ **`securities.cik` は複数クラス株で重複する。** 財務事実だけで決まる指標は
`cik` ごとに一度順位付けし、同じ `cik` の銘柄へ同じ Percentile を配る。
⚠ **これは実装判断ではなく式の一部である**（正本 5-2-1章 `:2066-2067`）。
`cik` 単位で数えるべきところを銘柄単位で数えると、複数クラス株のある企業が
母集団で二重に数えられ、他社の順位まで動く。

⚠ **母集団に入れないもの**（5-2章）: `算出対象外`・`? データ不足`・
`model_out_of_scope`・成長率の状態遷移で固定点になった銘柄。
判定は `MetricScore.in_population` が済ませている。
⚠ **`zero_denominator` は母集団に入れる**（上端値で順位付け。除外3つと混同しない）。
"""

from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction

from src.scoring.metric_score import MetricScore
from src.scoring.metric_spec import METRIC_SPECS, ranking_unit_of
from src.scoring.ranking import percentile_ranks
from src.scoring.tag_selection import RankingUnit


@dataclass(frozen=True)
class Entrant:
    """母集団の候補1件。`prepared` は `prepare_metric` の出力。"""

    security_id: str
    cik: str
    prepared: MetricScore


def assign_percentiles(
    entrants: Sequence[Entrant], *, metric: str
) -> dict[str, Fraction]:
    """母集団に入るものへ Percentile を配る。`security_id` をキーに返す。

    母集団に入らないものはキーを持たない（`finalize_metric` へ None を渡すため）。
    """
    # 「値」と「どの指標か」の食い違い検出。母集団に入らない Entrant も対象にする
    # （MetricScore は必ず metric を持つため、除外されるものも取り違えを検出できる）。
    # 契約検査は raise で行う（`python -O` で消える assert は使わない。src/scoring/
    # 配下の禁止規定。ytd_quarterize.py:82 に倣う）
    for e in entrants:
        if e.prepared.metric != metric:
            raise ValueError(
                f"{e.security_id}: metric の食い違い"
                f"（期待={metric!r} 実際={e.prepared.metric!r}）"
            )

    valid = [e for e in entrants if e.prepared.in_population]
    if not valid:
        return {}

    higher_is_better = METRIC_SPECS[metric].higher_is_better

    unit = ranking_unit_of(metric)
    if unit is RankingUnit.SECURITY:
        values = [_ranking_input(e) for e in valid]
        ranks = percentile_ranks(values, higher_is_better=higher_is_better)
        return {e.security_id: r for e, r in zip(valid, ranks, strict=True)}

    # cik 単位。1社1票にしてから順位付けし、同じ cik の銘柄へ同じ値を配る
    by_cik: dict[str, Fraction] = {}
    for e in valid:
        value = _ranking_input(e)
        existing = by_cik.get(e.cik)
        if existing is not None and existing != value:
            raise ValueError(
                f"{metric}: 同じ cik {e.cik} で相対評価の入力が食い違います"
                f"（{existing} != {value}）"
            )
        by_cik[e.cik] = value

    ciks = list(by_cik)
    ranks = percentile_ranks(
        [by_cik[c] for c in ciks], higher_is_better=higher_is_better
    )
    per_cik = dict(zip(ciks, ranks, strict=True))
    return {e.security_id: per_cik[e.cik] for e in valid}


def _ranking_input(entrant: Entrant) -> Fraction:
    value = entrant.prepared.ranking_input
    if value is None:
        raise ValueError(
            f"{entrant.security_id}: in_population なのに ranking_input が None です"
        )
    return value
