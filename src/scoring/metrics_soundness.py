"""財務健全性の3指標を計算する（3b-2 Task 8。正本 4-4章 1638〜1655行）。

| 指標 | ウェイト | 計算 |
|---|---|---|
| 自己資本比率 | 40% | Stockholders' Equity ÷ Total Assets（最新四半期末） |
| FCF Margin | 35% | FCF (TTM) ÷ Revenue (TTM) |
| Current Ratio | 25% | Current Assets ÷ Current Liabilities（最新四半期末） |

⚠ **自己資本比率の分子は総株主資本**（`StockholdersEquity`）（正本 4-1-7章 815〜828行）。
Task 7 の ROE の分母は普通株主資本なので取り違えない。

⚠ **自己資本比率・FCF Margin は負でもデータ不足にしない**（正本1648〜1649行）。
負の比としてそのまま `MetricValue` に保持する。

⚠ **Current Liabilities（Current Ratio の分母）だけは基本規則から外れる**
（正本 4-1-10-1章）。0を`算出対象外`にすると健全な企業を不当に下げるため、
`denominator.py` の `classify_current_liabilities` に判定を委ねる。ここでは
`AssetsCurrent < 0` や「0が所定条件を満たすか」を自分で判定しない。

このパッケージ（src/scoring/）は純粋ロジックだけを置く。
HTTP・DB・ファイルを import しない。
"""

from datetime import date

from src.scoring.denominator import (
    DenominatorRole,
    check_denominator,
    classify_current_liabilities,
)
from src.scoring.fcf import FcfTtm
from src.scoring.metric_value import MetricInput, MetricOutcome, MetricValue, ratio_of
from src.scoring.periods import quarters_aligned_by_qtrs
from src.scoring.provenance import BalanceValue, TtmValue
from src.scoring.values import Available, Missing, MissingKind

# 指標キーの文字列。正本に規定が無いため監督が確定した（2026-09-15 監督裁定。
# `metrics_profitability.py` にならう）。`MetricValue.metric` へそのまま載る
EQUITY_RATIO = "equity_ratio"
FCF_MARGIN = "fcf_margin"
CURRENT_RATIO = "current_ratio"


def _check_balance(value: MetricInput[BalanceValue], role: str) -> None:
    """由来が BalanceValue かを実行時にも確かめる（`metrics_profitability.py` の
    `_check_ttm` と同じ流儀）。"""
    if not isinstance(value.provenance, BalanceValue):
        raise ValueError(
            f"{role} の provenance は BalanceValue にしてください: "
            f"{type(value.provenance).__name__}"
        )


def _check_ttm(value: MetricInput[TtmValue], role: str) -> None:
    """由来が TtmValue かを実行時にも確かめる（`metrics_profitability.py` の
    `_check_ttm` と同じ流儀）。"""
    if not isinstance(value.provenance, TtmValue):
        raise ValueError(
            f"{role} の provenance は TtmValue にしてください: "
            f"{type(value.provenance).__name__}"
        )


def _check_fcf_ttm(value: object, role: str) -> None:
    """`fcf` 引数が `FcfTtm` そのものかを実行時にも確かめる。

    `fcf` は `MetricInput` で包まずに受け取る契約（正本 4-1-8章 865行が禁じる
    「営業CFとCapExを別々にTTM化して引いた値」を渡せてしまうのを防ぐため）。
    型注釈だけでは実行時に守られないので、ここでも同じ流儀で実行時検査を置く。
    """
    if not isinstance(value, FcfTtm):
        raise ValueError(f"{role} は FcfTtm にしてください: {type(value).__name__}")


def equity_ratio(
    *,
    stockholders_equity: MetricInput[BalanceValue],
    total_assets: MetricInput[BalanceValue],
) -> MetricOutcome:
    """自己資本比率 = Stockholders' Equity ÷ Total Assets（最新四半期末）（ウェイト40%）。

    ⚠ **分子は総株主資本**（`StockholdersEquity`）。ROE（Task 7）の分母である
    普通株主資本とは別物なので取り違えない。
    残高どうしは同一四半期末で組む（正本 584行・4-1-11章。許容差0日）。
    end が一致しなければ `Missing(DATA_INSUFFICIENT)`。
    分母の非正値判定は `denominator.py` の `TOTAL_ASSETS`
    （Assets=0 は算出対象外、Assets<0 はデータ不足＋要確認）に委ねる。自分で
    条件を書かない。
    ⚠ **自己資本が0以下でもデータ不足にしない**（正本1648行）。負の比として
    そのまま返る。
    """
    _check_balance(stockholders_equity, "stockholders_equity")
    _check_balance(total_assets, "total_assets")
    if stockholders_equity.provenance.end != total_assets.provenance.end:
        return Missing(
            MissingKind.DATA_INSUFFICIENT,
            "StockholdersEquityとTotal Assetsの残高日付が一致しません",
        )
    missing = check_denominator(DenominatorRole.TOTAL_ASSETS, total_assets)
    if missing is not None:
        return missing
    return Available(
        MetricValue(
            metric=EQUITY_RATIO,
            ratio=ratio_of(stockholders_equity, total_assets),
            inputs=(stockholders_equity, total_assets),
        )
    )


def fcf_margin(*, fcf: FcfTtm, revenue: MetricInput[TtmValue]) -> MetricOutcome:
    """FCF Margin = FCF (TTM) ÷ Revenue (TTM)（ウェイト35%）。

    ⚠ **分子は `FcfTtm` そのものを受け取る。** `MetricInput` はこの関数の中で
    組み立てる（営業CFとCapExを別々にTTM化して引いた値を渡せる形にしない。
    正本 4-1-8章 865行が禁じる）。`source` は `"fcf"`（`metric_value.py` 38行目の
    コメントが挙げる例）。
    ⚠ **分子と分母のTTM構成四半期が一致しなければ `Missing(DATA_INSUFFICIENT)`**
    （`metrics_profitability.py` の `operating_margin` と同じ
    `periods.quarters_aligned_by_qtrs` ＋ `fye_month` 一致の検査。企業ごとに
    Operating CF・CapExはRevenueよりTTMを組める最新四半期が1つ前までしかないことが
    ある。理由・線引きは `quarters_aligned_by_qtrs` のdocstring）。
    ⚠ **`(end, qtrs)` が一致していても `fye_month` が違えば別のグリッド点として
    弾く**（設計 12-7-3章。`operating_margin` と同じ理由）。
    `check_denominator` より先に置く理由も同じ（期間の食い違いを分母の正負より
    先に弾くほうが素直）。
    分母の非正値判定は `denominator.py` の `REVENUE_TTM`（`operating_margin` と
    同じ）に委ねる。
    ⚠ **FCFが負でもデータ不足にしない**（正本1649行）。負の比としてそのまま返る。
    """
    _check_fcf_ttm(fcf, "fcf")
    _check_ttm(revenue, "revenue")
    fcf_quarters = fcf.quarters
    revenue_quarters = revenue.provenance.quarters
    if not quarters_aligned_by_qtrs(
        [(q.end, q.qtrs) for q in fcf_quarters],
        [(q.end, q.qtrs) for q in revenue_quarters],
    ) or not all(
        a.fye_month == b.fye_month for a, b in zip(fcf_quarters, revenue_quarters)
    ):
        return Missing(
            MissingKind.DATA_INSUFFICIENT,
            "FCFとRevenueのTTM構成四半期が一致しません",
        )
    fcf_input = MetricInput(
        role="fcf", source="fcf", val=fcf.val, scale=fcf.scale, provenance=fcf
    )
    missing = check_denominator(DenominatorRole.REVENUE_TTM, revenue)
    if missing is not None:
        return missing
    return Available(
        MetricValue(
            metric=FCF_MARGIN,
            ratio=ratio_of(fcf_input, revenue),
            inputs=(fcf_input, revenue),
        )
    )


def current_ratio(
    *,
    assets_current: BalanceValue,
    liabilities_current: BalanceValue,
    adopted_accn: str,
    quarter_end: date,
) -> MetricOutcome:
    """Current Ratio = Current Assets ÷ Current Liabilities（最新四半期末）（ウェイト25%）。

    ⚠ **Current Liabilities = 0 を「Current Ratio = ∞ ＝ 最高に健全」としない**
    （正本 4-1-10-1章 962〜1000行）。判定は `denominator.py` の
    `classify_current_liabilities` に委ねる。`adopted_accn` と `quarter_end` は
    そのまま転送し、ここでは条件を自分で判定しない。
    ⚠ **`AssetsCurrent < 0` の検査も `classify_current_liabilities` が担う**
    （ここに二重に置かない）。
    `USABLE` を返したときだけ比率を計算し、それ以外は返ってきた `Missing` を
    そのまま返す。
    """
    _, missing = classify_current_liabilities(
        assets_current=assets_current,
        liabilities_current=liabilities_current,
        adopted_accn=adopted_accn,
        quarter_end=quarter_end,
    )
    if missing is not None:
        return missing

    numerator = MetricInput(
        role="assets_current",
        source="assets_current",
        val=assets_current.val,
        scale=assets_current.scale,
        provenance=assets_current,
    )
    denominator_input = MetricInput(
        role="liabilities_current",
        source="liabilities_current",
        val=liabilities_current.val,
        scale=liabilities_current.scale,
        provenance=liabilities_current,
    )
    return Available(
        MetricValue(
            metric=CURRENT_RATIO,
            ratio=ratio_of(numerator, denominator_input),
            inputs=(numerator, denominator_input),
        )
    )
