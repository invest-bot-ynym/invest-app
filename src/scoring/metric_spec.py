"""指標1本ぶんの評価属性（軸・ウェイト・向き・profile・ranking_unit）。

⚠ **`tag_selection.SPECS` は「XBRL 入力」の辞書で、この辞書は「指標」の辞書である。**
`revenue` は入力、`revenue_growth` は指標。両者を混ぜないこと。

⚠ **指標の `ranking_unit` は入力から導出する**（正本 5-2-1章。2026-09-16 に正本へ明記した）。
正本 5-2-1章の判定基準は「株価・出来高を含むか」なので、
入力が全て `cik` 単位なら `cik`、1つでも銘柄単位を含めば銘柄になる。
⚠ **値を持つのは入力の辞書（`tag_selection.SPECS`）だけ。** この辞書は値を持たない。
"""

from dataclasses import dataclass
from enum import Enum
from fractions import Fraction

from src.scoring.tag_selection import SPECS, RankingUnit

GENERAL_COMPANY = "general_company"


class Axis(Enum):
    """評価軸（設計 2-1章）。正本の評価軸は5つ。

    ⚠ バリュエーションと Technical は 3c-5 で登録した
    （株価由来は `ranking_unit_override` で銘柄単位。10-17章・F2）。
    3b-4 が Rotation / Multibagger Score を5軸で合成するために識別子が要る
    （7-2章・7-3章）。
    """

    GROWTH = "growth"
    PROFITABILITY = "profitability"
    SOUNDNESS = "soundness"
    VALUATION = "valuation"
    TECHNICAL = "technical"


@dataclass(frozen=True)
class MetricScoringSpec:
    """指標1本の評価属性。

    `input_names` は `tag_selection.SPECS` のキー。`ranking_unit` の導出にだけ使う。

    ⚠ `ranking_unit_override` は株価由来の指標だけに使う（3c-5 F2）。財務指標は
    `input_names` から自動導出するが、価格指標は `tag_selection.SPECS` に無い入力
    （株価・出来高・テクニカル指標そのもの）から作るため `input_names=()` になり、
    導出できない。その代わりに銘柄単位を明示する。
    """

    metric: str
    axis: Axis
    weight: Fraction
    higher_is_better: bool
    applicable_profiles: frozenset[str]
    input_names: tuple[str, ...]
    ranking_unit_override: RankingUnit | None = None


def _derive_ranking_unit(input_names: tuple[str, ...]) -> RankingUnit:
    """入力の順位付け単位から、指標の順位付け単位を導く（設計 5-2-1章）。

    ⚠ 1つでも銘柄単位の入力を含めば銘柄単位。株価・出来高を含む指標を
    `cik` 単位で順位付けすると、複数クラス株で別々の値が1つに潰れる。
    """
    for name in input_names:
        if SPECS[name].ranking_unit is RankingUnit.SECURITY:
            return RankingUnit.SECURITY
    return RankingUnit.CIK


def _metric(
    metric: str, axis: Axis, weight: tuple[int, int], input_names: tuple[str, ...]
) -> MetricScoringSpec:
    return MetricScoringSpec(
        metric=metric,
        axis=axis,
        weight=Fraction(*weight),
        # 財務9指標はすべて「高いほど高得点」。低いほど高得点の指標は 3c-5 の PBR
        higher_is_better=True,
        applicable_profiles=frozenset({GENERAL_COMPANY}),
        input_names=input_names,
    )


def _price_metric(
    metric: str, axis: Axis, weight: tuple[int, int], *, higher_is_better: bool = True
) -> MetricScoringSpec:
    """株価由来の指標を登録する（3c-5 F2）。

    `tag_selection.SPECS` に入力を持たない（`input_names=()`）ので、財務指標のように
    `_derive_ranking_unit` で導けない。`ranking_unit_override=SECURITY` を明示する
    （5-2-1章「株価・出来高を含む指標」は銘柄単位）。
    """
    return MetricScoringSpec(
        metric=metric,
        axis=axis,
        weight=Fraction(*weight),
        higher_is_better=higher_is_better,
        applicable_profiles=frozenset({GENERAL_COMPANY}),
        input_names=(),
        ranking_unit_override=RankingUnit.SECURITY,
    )


# ウェイトの正本は 4-2章（成長性）・4-3章（収益性）・4-4章（財務健全性）。
# 変更するときは必ず正本を先に直す。各軸の合計はちょうど 1 になること。
METRIC_SPECS: dict[str, MetricScoringSpec] = {
    spec.metric: spec
    for spec in (
        # 成長性（4-2章）。⚠ この軸は期間が混在する（TTM と FY）。揃え直さない
        _metric("revenue_growth", Axis.GROWTH, (40, 100), ("revenue",)),
        _metric("eps_growth", Axis.GROWTH, (35, 100), ("eps_diluted",)),
        _metric(
            "operating_income_growth", Axis.GROWTH, (25, 100), ("operating_income",)
        ),
        # 収益性（4-3章）
        _metric(
            "operating_margin", Axis.PROFITABILITY, (40, 100),
            ("operating_income", "revenue"),
        ),
        _metric(
            "return_on_equity", Axis.PROFITABILITY, (35, 100),
            ("net_income", "stockholders_equity"),
        ),
        _metric(
            "net_margin", Axis.PROFITABILITY, (25, 100),
            ("net_income", "revenue"),
        ),
        # 財務健全性（4-4章）
        _metric(
            "equity_ratio", Axis.SOUNDNESS, (40, 100),
            ("stockholders_equity", "total_assets"),
        ),
        _metric(
            "fcf_margin", Axis.SOUNDNESS, (35, 100),
            ("operating_cash_flow", "capex", "revenue"),
        ),
        _metric(
            "current_ratio", Axis.SOUNDNESS, (25, 100),
            ("assets_current", "liabilities_current"),
        ),
        # バリュエーション（4-5章・10-17章 F2）。株価が要るので 3c-5 で登録した
        _price_metric("earnings_yield", Axis.VALUATION, (40, 100)),
        _price_metric("fcf_yield", Axis.VALUATION, (35, 100)),
        _price_metric("pbr", Axis.VALUATION, (25, 100), higher_is_better=False),
        # Technical（4-6章・10-17章 F2）。Momentum（RSI 50%＋MACD 50%・軸内20%）は
        # 全要素必須・再配分なしのもとでは要素内加重平均と軸の加重和が同じ値になるので
        # rsi 10%・macd 10% の2指標に平らにした
        _price_metric("trend", Axis.TECHNICAL, (35, 100)),
        _price_metric("relative_strength", Axis.TECHNICAL, (35, 100)),
        _price_metric("rsi", Axis.TECHNICAL, (10, 100)),
        _price_metric("macd", Axis.TECHNICAL, (10, 100)),
        _price_metric("volume", Axis.TECHNICAL, (10, 100)),
    )
}


def ranking_unit_of(metric: str) -> RankingUnit:
    """指標の順位付け単位を返す（設計 5-2-1章）。

    ⚠ `ranking_unit_override` があればそれを優先する（株価由来の指標。3c-5 F2）。
    """
    spec = METRIC_SPECS[metric]
    if spec.ranking_unit_override is not None:
        return spec.ranking_unit_override
    return _derive_ranking_unit(spec.input_names)
