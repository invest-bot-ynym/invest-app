"""収益性の3指標を計算する（3b-2 Task 7後半。正本 4-3章 1585〜1637行）。

| 指標 | ウェイト | 計算 |
|---|---|---|
| 営業利益率 | 40% | Operating Income (TTM) ÷ Revenue (TTM) |
| ROE | 35% | 純利益 (TTM) ÷ 平均株主資本合計 |
| 純利益率 | 25% | 純利益 (TTM) ÷ Revenue (TTM) |

⚠ **純利益率・ROE の分子は `NetIncomeLoss`**（親会社株主に帰属する純利益。
優先株主の取り分を含む）。引数名は `net_income` で統一する。
2026-09-23 に普通株主帰属純利益から一般形へ定義変更した（計画 N1。近似ではなく
定義の変更で、ROE の分母も優先株を含む株主資本合計へ揃えた）。

⚠ **純利益が負でもデータ不足にしない**（正本1626行）。負の ROE・負の利益率として
そのまま `MetricValue` に保持する。`classify_growth` / `GrowthTransition`
（成長性の非正値処理。正本 4-2-1章）はここでは使わない。あの表は成長率専用で、
収益性の3指標はどれも素直な比（`ratio_of`）であって成長率ではない。

このパッケージ（src/scoring/）は純粋ロジックだけを置く。
HTTP・DB・ファイルを import しない。
"""

from src.scoring.average_equity import AverageEquityValue
from src.scoring.denominator import DenominatorRole, check_denominator
from src.scoring.metric_value import MetricInput, MetricOutcome, MetricValue, ratio_of
from src.scoring.periods import quarters_aligned_by_qtrs
from src.scoring.provenance import TtmValue
from src.scoring.values import Available, Missing, MissingKind

# 指標キーの文字列。正本に規定が無いため監督が確定した（2026-09-15 監督裁定。
# `metrics_growth.py` 31行目にならう）。`MetricValue.metric` へそのまま載る
OPERATING_MARGIN = "operating_margin"
NET_MARGIN = "net_margin"
RETURN_ON_EQUITY = "return_on_equity"


def _check_ttm(value: MetricInput[TtmValue], role: str) -> None:
    """由来が TtmValue かを実行時にも確かめる（`metrics_growth.py` の `_check_ttm` と同じ流儀）。

    型注釈だけでは実行時に守られない（mypy を通らない呼び出しでも動いてしまう）。
    """
    if not isinstance(value.provenance, TtmValue):
        raise ValueError(
            f"{role} の provenance は TtmValue にしてください: "
            f"{type(value.provenance).__name__}"
        )


def _check_average_equity(value: MetricInput[AverageEquityValue], role: str) -> None:
    """由来が AverageEquityValue かを実行時にも確かめる（ROE の分母専用）。"""
    if not isinstance(value.provenance, AverageEquityValue):
        raise ValueError(
            f"{role} の provenance は AverageEquityValue にしてください: "
            f"{type(value.provenance).__name__}"
        )


def operating_margin(
    *, operating_income: MetricInput[TtmValue], revenue: MetricInput[TtmValue]
) -> MetricOutcome:
    """営業利益率 = Operating Income (TTM) ÷ Revenue (TTM)（ウェイト40%）。

    ⚠ **分子と分母のTTM構成四半期が一致しなければ `Missing(DATA_INSUFFICIENT)`**
    （`periods.quarters_aligned_by_qtrs` で `(end, qtrs)` の一致を見る。企業によって
    Operating Income は Revenue より TTM を組める最新四半期が1つ前までしかないことが
    あり、異なる12か月を割り合わせた比率を返さないため。詳細は
    `quarters_aligned_by_qtrs` の docstring）。
    ⚠ **`(end, qtrs)` が一致していても `fye_month` が違えば別のグリッド点として
    弾く**（設計 12-7-3章。同じ end・qtrs でも決算期のグリッドが違えば同じ期間とは
    言えない）。`quarters_aligned_by_qtrs` は `fye_month` を見ないので、ここで
    別途そろえて検査する。
    この検査を `check_denominator` より先に置く。期間そのものが食い違って
    いるなら、分母の正負を見るより先に弾くほうが素直なため。
    分母の非正値判定は `denominator.py` の `REVENUE_TTM`
    （Revenue=0 は算出対象外、Revenue<0 はデータ不足＋要確認）に委ねる。
    自分で0や負の条件を書かない。
    """
    _check_ttm(operating_income, "operating_income")
    _check_ttm(revenue, "revenue")
    operating_income_quarters = operating_income.provenance.quarters
    revenue_quarters = revenue.provenance.quarters
    if not quarters_aligned_by_qtrs(
        [(q.end, q.qtrs) for q in operating_income_quarters],
        [(q.end, q.qtrs) for q in revenue_quarters],
    ) or not all(
        a.fye_month == b.fye_month
        for a, b in zip(operating_income_quarters, revenue_quarters)
    ):
        return Missing(
            MissingKind.DATA_INSUFFICIENT,
            "Operating IncomeとRevenueのTTM構成四半期が一致しません",
        )
    missing = check_denominator(DenominatorRole.REVENUE_TTM, revenue)
    if missing is not None:
        return missing
    return Available(
        MetricValue(
            metric=OPERATING_MARGIN,
            ratio=ratio_of(operating_income, revenue),
            inputs=(operating_income, revenue),
        )
    )


def net_margin(
    *, net_income: MetricInput[TtmValue], revenue: MetricInput[TtmValue]
) -> MetricOutcome:
    """純利益率 = 純利益（`NetIncomeLoss`, TTM）÷ Revenue (TTM)（ウェイト25%）。

    ⚠ **分子と分母のTTM構成四半期が一致しなければ `Missing(DATA_INSUFFICIENT)`**
    （`operating_margin` と同じ `periods.quarters_aligned_by_qtrs` ＋ `fye_month`
    一致の検査。理由・線引きはそちらのdocstringを参照）。`check_denominator` より
    先に置く理由も同じ。
    分母の非正値判定は `operating_margin` と同じ `REVENUE_TTM` に委ねる。
    ⚠ **純利益が負でもデータ不足にしない**（正本1626行）。負の純利益率として
    そのまま返る（`ratio_of` が実額の符号をそのまま比にする）。
    """
    _check_ttm(net_income, "net_income")
    _check_ttm(revenue, "revenue")
    net_income_quarters = net_income.provenance.quarters
    revenue_quarters = revenue.provenance.quarters
    if not quarters_aligned_by_qtrs(
        [(q.end, q.qtrs) for q in net_income_quarters],
        [(q.end, q.qtrs) for q in revenue_quarters],
    ) or not all(
        a.fye_month == b.fye_month
        for a, b in zip(net_income_quarters, revenue_quarters)
    ):
        return Missing(
            MissingKind.DATA_INSUFFICIENT,
            "純利益とRevenueのTTM構成四半期が一致しません",
        )
    missing = check_denominator(DenominatorRole.REVENUE_TTM, revenue)
    if missing is not None:
        return missing
    return Available(
        MetricValue(
            metric=NET_MARGIN,
            ratio=ratio_of(net_income, revenue),
            inputs=(net_income, revenue),
        )
    )


def return_on_equity(
    *,
    net_income: MetricInput[TtmValue],
    average_equity: MetricInput[AverageEquityValue],
) -> MetricOutcome:
    """ROE = 純利益（`NetIncomeLoss`, TTM）÷ 平均株主資本合計（ウェイト35%）。

    ⚠ **ここには `operating_margin` / `net_margin` と同じTTM四半期一致検査を
    置かない。** `average_stockholders_equity` が期首・期末の残高日付をTTM期首・
    期末（1つ前の決算期末グリッド点＝`opening_balance_end`・
    `ttm.quarters[-1].end`）と許容差0日で既に検査済みであり、呼び出し側（`_roe_metric`）は分子と同じ `TtmValue` を
    その `ttm` 引数へ渡す契約なので、分子と分母のTTMは常に同一。二重に検査すると
    冗長になる。
    ⚠ **分母は平均株主資本合計**（`StockholdersEquity` の期首・期末平均。
    `average_stockholders_equity` が導く `AverageEquityValue`）。優先株は控除しない
    （分子の `NetIncomeLoss` が優先株主の取り分を含むので範囲を揃える。
    2026-09-23 に普通株主資本から変更。計画 N1・N3）。
    分母の非正値判定は `denominator.py` の `AVERAGE_STOCKHOLDERS_EQUITY`
    （0以下はROE算出対象外＝`NOT_APPLICABLE`。要確認は立てない）に委ねる。
    ⚠ **純利益が負でもデータ不足にしない**（正本1626行）。負のROEとしてそのまま返る。
    """
    _check_ttm(net_income, "net_income")
    _check_average_equity(average_equity, "average_equity")
    missing = check_denominator(DenominatorRole.AVERAGE_STOCKHOLDERS_EQUITY, average_equity)
    if missing is not None:
        return missing
    return Available(
        MetricValue(
            metric=RETURN_ON_EQUITY,
            ratio=ratio_of(net_income, average_equity),
            inputs=(net_income, average_equity),
        )
    )
