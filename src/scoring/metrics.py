"""9指標を束ねる入口（3b-2 Task 9。取得側・計算側・ROE用の取得ヘルパー）。

正本 4-2〜4-4章。範囲書の完了条件「スコア化せず、各指標の `計算値` /
`データ不足` を単独確認できる」に対応する。これが **3b-2 の完了条件そのもの**
（計画 docs/plans/2026-09-11-3b2-metrics.md Task 9）。

このファイルは **`compute_metrics`（計算側）**・**`collect_inputs`（取得側。
`FactsProvider` から `MetricInputs` 全体を組み立てる）**・
**`collect_common_equity`（Red Flag「普通株主資本が0以下」と PBR 用の普通株主資本を
1時点ぶん組み立てるヘルパー。ROE は 2026-09-23 に株主資本合計へ変更したので、
`collect_inputs` からは呼ばない。計画 N1・N5）**・
**`collect_red_flag_inputs`（財務 Red Flag 5種の入力 `FinancialRedFlagInputs` を
`MetricInputs` から組み立てるヘルパー。3c-5 Task 4）**を持つ。

- **取得（`collect_inputs`）と計算（`compute_metrics`）を分ける。**
  ⚠ **`compute_metrics` は純粋関数**（固定入力だけで単独確認できる。
  HTTP・DB・ファイルを import しない）。
- **`NotAcquired` の伝播を `Missing` の判定より先に行う**（`values.py` の
  `propagate_not_acquired`）。3経路（YoY 成長率・FCF・ROE）それぞれで守る。
- **`window_comparable` が `False` の指標は `Missing(COMPARISON_BASIS_CHANGED)`**
  （正本 4-1-6章）。これは YoY 成長率（Revenue・Operating Income）にだけ効く。
  TTM 単独で足りる利益率・FCF Margin は `window_comparable=False` でも保持する。
- **残高の基準日（`latest_balance_end`）は TTM と独立。** TTM が1本も組めなくても、
  同日の残高が揃えば自己資本比率・Current Ratio は計算できる。
- ⚠ **軸へ集約しない。**「1要素でも欠けたら軸ごと `? データ不足`」（正本 3-2章）は
  3b-3 の担当。ここは指標を9本返すところまで。

⚠ **このファイルだけ `assert isinstance(...)` を使う**（`src/scoring/` の他は使わない）。
理由は `_combine` の設計にある。`NotAcquired` を `Missing` より先に見る順序を
**一箇所に集める**ことを優先したので、呼び出し側では型が絞れず、mypy のための
型絞り込みが要る。各関数で個別に `isinstance` 分岐すれば `assert` は消えるが、
**順序の再実装が9箇所へ散る**＝計画が「初版で3か所化けた」と警告した状態へ戻る。
`assert` は `python -O` で消えるが、**実行時の安全性は `_combine` が担っている**ので
振る舞いは変わらない（消えて困るのは mypy の型絞り込みだけ）。

このパッケージ（src/scoring/）は純粋ロジックだけを置く。
HTTP・DB・ファイルを import しない。
"""

from dataclasses import dataclass
from datetime import date, datetime

from src.scoring.average_equity import average_stockholders_equity
from src.scoring.common_equity import (
    CommonEquityValue,
    PreferredEvidence,
    PreferredShareFact,
    derive_common_equity,
)
from src.scoring.fcf import FcfTtm, build_fcf_quarters, build_fcf_ttm
from src.scoring.financial_red_flags import FinancialRedFlagInputs
from src.scoring.metric_value import MetricInput, MetricOutcome
from src.scoring.metrics_growth import (
    EPS_GROWTH,
    OPERATING_INCOME_GROWTH,
    REVENUE_GROWTH,
    eps_growth,
    operating_income_growth,
    revenue_growth,
)
from src.scoring.metrics_profitability import (
    NET_MARGIN,
    OPERATING_MARGIN,
    RETURN_ON_EQUITY,
    net_margin,
    operating_margin,
    return_on_equity,
)
from src.scoring.metrics_soundness import (
    CURRENT_RATIO,
    EQUITY_RATIO,
    FCF_MARGIN,
    current_ratio,
    equity_ratio,
    fcf_margin,
)
from src.scoring.normalize import (
    FactsProvider,
    FyValue,
    NormalizedFyMetric,
    NormalizedPeriodMetric,
    normalize_balance,
    normalize_fy_metric,
    normalize_period_metric,
)
from src.scoring.periods import opening_balance_end
from src.scoring.point_in_time import CandidateFact
from src.scoring.provenance import BalanceValue, TtmValue
from src.scoring.tag_selection import SPECS
from src.scoring.values import (
    Available,
    Datum,
    Missing,
    MissingKind,
    NotAcquired,
    propagate_not_acquired,
)


@dataclass(frozen=True)
class MetricInputs:
    """9指標の計算に要る正規化済みの入力（3b-1 の出力をそのまま持つ）。

    `collect_inputs`（`FactsProvider` から本型を組む取得側。このファイル末尾）が
    組み立て、`compute_metrics` が受け取る契約として使う。
    """

    revenue: NormalizedPeriodMetric
    operating_income: NormalizedPeriodMetric
    net_income: NormalizedPeriodMetric
    operating_cash_flow: NormalizedPeriodMetric
    capex: NormalizedPeriodMetric
    eps_diluted: NormalizedFyMetric
    stockholders_equity: Datum[BalanceValue]
    total_assets: Datum[BalanceValue]
    assets_current: Datum[BalanceValue]
    liabilities_current: Datum[BalanceValue]
    # ⚠ ROE の分母（平均株主資本合計）の期首・期末。基準日は net_income の TTM から
    #    決める（collect_inputs の責務。計画 N4）
    opening_stockholders_equity: Datum[BalanceValue]
    closing_stockholders_equity: Datum[BalanceValue]
    # ⚠ 残高の基準日。TTM とは独立に決める（collect_inputs の責務。正本 4-4章）
    latest_balance_end: date | None
    # ⚠ Current Ratio の所定条件の比較相手。latest_balance_end の残高を
    #    採用したときの submission（collect_inputs が total_assets の採用元から組む）
    adopted_accn: str | None


@dataclass(frozen=True)
class MetricSet:
    """9指標の結果（軸ごとに束ねるだけ。0〜100変換・軸集約はしない）。"""

    growth: dict[str, MetricOutcome]
    profitability: dict[str, MetricOutcome]
    soundness: dict[str, MetricOutcome]


def previous_quarter_end(ttm: TtmValue) -> date:
    """ROE の期首基準日（TTM 最古四半期の1つ前の決算期末グリッド点の `end`）。

    `opening_balance_end`（periods.py）が使う式と同じ
    （正本 4-3-1章 1604〜1637行）。`collect_inputs`（別タスク）が
    期首の基準日を決めるときに呼ぶ。
    """
    oldest = ttm.quarters[0]
    return opening_balance_end(oldest.end, fye_month=oldest.fye_month)


def _combine(*datums: Datum[object]) -> Missing | NotAcquired | None:
    """待ったをかける理由を1つ返す（`NotAcquired` → 最初の `Missing` の順）。

    全部 `Available` なら `None`（呼び出し側は通常の計算へ進む）。
    ⚠ **`NotAcquired` の伝播判定を必ず `Missing` より先に行う**
    （計画 Task 9。初版はここの順序が逆で `? データ不足` へ化けていた）。
    """
    na = propagate_not_acquired(*datums)
    if na is not None:
        return na
    for d in datums:
        if isinstance(d, Missing):
            return d
    return None


def _ttm_metric_input(role: str, source: str, value: TtmValue) -> MetricInput[TtmValue]:
    """TTM 由来の `MetricInput` を組む（成長性・収益性・FCF Margin の共通部品）。"""
    return MetricInput(role=role, source=source, val=value.val, scale=value.scale, provenance=value)


def _balance_metric_input(role: str, source: str, value: BalanceValue) -> MetricInput[BalanceValue]:
    """残高由来の `MetricInput` を組む（自己資本比率専用。Current Ratio は
    `current_ratio` が内部で組むのでここを通らない）。"""
    return MetricInput(role=role, source=source, val=value.val, scale=value.scale, provenance=value)


def _fy_metric_input(role: str, source: str, value: FyValue) -> MetricInput[FyValue]:
    """FY 由来の `MetricInput` を組む（Diluted EPS 成長率専用）。"""
    return MetricInput(role=role, source=source, val=value.val, scale=value.scale, provenance=value)


# --- 成長性 -------------------------------------------------------------------


def _revenue_growth_metric(period: NormalizedPeriodMetric) -> MetricOutcome:
    """売上高成長率（1年前TTM → 直近TTM）。"""
    current = period.current_ttm
    prior = period.prior_ttm
    blocked = _combine(current, prior)
    if blocked is not None:
        return blocked
    if period.window_comparable is False:
        return Missing(MissingKind.COMPARISON_BASIS_CHANGED, f"{period.metric}の比較期間が変更されました")
    assert isinstance(current, Available)
    assert isinstance(prior, Available)
    return revenue_growth(
        prior=_ttm_metric_input("prior", "revenue", prior.value),
        current=_ttm_metric_input("current", "revenue", current.value),
    )


def _operating_income_growth_metric(period: NormalizedPeriodMetric) -> MetricOutcome:
    """営業利益成長率（1年前TTM → 直近TTM）。"""
    current = period.current_ttm
    prior = period.prior_ttm
    blocked = _combine(current, prior)
    if blocked is not None:
        return blocked
    if period.window_comparable is False:
        return Missing(MissingKind.COMPARISON_BASIS_CHANGED, f"{period.metric}の比較期間が変更されました")
    assert isinstance(current, Available)
    assert isinstance(prior, Available)
    return operating_income_growth(
        prior=_ttm_metric_input("prior", "operating_income", prior.value),
        current=_ttm_metric_input("current", "operating_income", current.value),
    )


def _eps_growth_metric(fy: NormalizedFyMetric) -> MetricOutcome:
    """Diluted EPS 成長率（前FY → 直近FY）。

    ⚠ `NormalizedFyMetric` は `window_comparable` を持たない
    （FY は frames の期間長で選ぶだけで、比較基準の変更判定はTTM側だけの規則）。
    """
    current = fy.latest_fy
    prior = fy.prior_fy
    blocked = _combine(current, prior)
    if blocked is not None:
        return blocked
    assert isinstance(current, Available)
    assert isinstance(prior, Available)
    return eps_growth(
        prior=_fy_metric_input("prior", "eps_diluted", prior.value),
        current=_fy_metric_input("current", "eps_diluted", current.value),
    )


# --- 収益性 -------------------------------------------------------------------


def _operating_margin_metric(inputs: MetricInputs) -> MetricOutcome:
    """営業利益率（TTM単独。`window_comparable` は見ない）。"""
    operating_income = inputs.operating_income.current_ttm
    revenue = inputs.revenue.current_ttm
    blocked = _combine(operating_income, revenue)
    if blocked is not None:
        return blocked
    assert isinstance(operating_income, Available)
    assert isinstance(revenue, Available)
    return operating_margin(
        operating_income=_ttm_metric_input("operating_income", "operating_income", operating_income.value),
        revenue=_ttm_metric_input("revenue", "revenue", revenue.value),
    )


def _net_margin_metric(inputs: MetricInputs) -> MetricOutcome:
    """純利益率（TTM単独。`window_comparable` は見ない）。"""
    net_income = inputs.net_income.current_ttm
    revenue = inputs.revenue.current_ttm
    blocked = _combine(net_income, revenue)
    if blocked is not None:
        return blocked
    assert isinstance(net_income, Available)
    assert isinstance(revenue, Available)
    return net_margin(
        net_income=_ttm_metric_input("net_income", "net_income", net_income.value),
        revenue=_ttm_metric_input("revenue", "revenue", revenue.value),
    )


def _roe_metric(inputs: MetricInputs) -> MetricOutcome:
    """ROE（純利益 TTM ÷ 平均株主資本合計。計画 N1）。

    ⚠ **`NotAcquired` 伝播は `average_stockholders_equity` / `return_on_equity` ではなく
    ここが担う**（計画 Task 9）。純利益TTM・期首・期末の3値へ最初に
    `propagate_not_acquired` を適用し、該当すれば ROE をそのまま `NotAcquired` にして
    `average_stockholders_equity` を呼ばない。
    """
    net_income_ttm = inputs.net_income.current_ttm
    opening = inputs.opening_stockholders_equity
    closing = inputs.closing_stockholders_equity
    na = propagate_not_acquired(net_income_ttm, opening, closing)
    if na is not None:
        return na
    # ⚠ NotAcquired は伝播済みで除外されている。average_stockholders_equity は
    # NotAcquired を受け取らない契約なので、ここで型を絞ってから渡す
    assert not isinstance(net_income_ttm, NotAcquired)
    assert not isinstance(opening, NotAcquired)
    assert not isinstance(closing, NotAcquired)
    if isinstance(net_income_ttm, Missing):
        return net_income_ttm
    # opening/closing の Missing は average_stockholders_equity 自身が判定する
    # （期首・期末の end 一致検査を二重に持たないため）
    average = average_stockholders_equity(
        opening=opening, closing=closing, ttm=net_income_ttm.value
    )
    if isinstance(average, Missing):
        return average
    return return_on_equity(
        net_income=_ttm_metric_input("net_income", "net_income", net_income_ttm.value),
        average_equity=MetricInput(
            role="average_equity",
            source="average_stockholders_equity",
            val=average.value.val,
            scale=average.value.scale,
            provenance=average.value,
        ),
    )


# --- 財務健全性 ---------------------------------------------------------------


def _equity_ratio_metric(inputs: MetricInputs) -> MetricOutcome:
    """自己資本比率（最新四半期末の残高。TTM とは独立）。"""
    stockholders_equity = inputs.stockholders_equity
    total_assets = inputs.total_assets
    blocked = _combine(stockholders_equity, total_assets)
    if blocked is not None:
        return blocked
    assert isinstance(stockholders_equity, Available)
    assert isinstance(total_assets, Available)
    return equity_ratio(
        stockholders_equity=_balance_metric_input(
            "stockholders_equity", "stockholders_equity", stockholders_equity.value
        ),
        total_assets=_balance_metric_input("total_assets", "total_assets", total_assets.value),
    )


def _fcf_margin_metric(inputs: MetricInputs) -> MetricOutcome:
    """FCF Margin。

    ⚠ **FCF は四半期のまま渡す**（TTM どうしを引かない）。営業CFとCapExの
    `NotAcquired` は、`build_fcf_quarters` を呼ぶ前に伝播させる（計画 Task 9）。
    """
    operating_cash_flow = inputs.operating_cash_flow.current_ttm
    capex = inputs.capex.current_ttm
    revenue = inputs.revenue.current_ttm
    blocked = _combine(operating_cash_flow, capex, revenue)
    if blocked is not None:
        return blocked
    assert isinstance(operating_cash_flow, Available)
    assert isinstance(capex, Available)
    assert isinstance(revenue, Available)

    fcf_quarters = build_fcf_quarters(
        operating_cash_flow.value.quarters, capex.value.quarters
    )
    if isinstance(fcf_quarters, Missing):
        return fcf_quarters
    fcf_ttm = build_fcf_ttm(fcf_quarters)
    if isinstance(fcf_ttm, Missing):
        return fcf_ttm

    return fcf_margin(
        fcf=fcf_ttm.value,
        revenue=_ttm_metric_input("revenue", "revenue", revenue.value),
    )


def collect_fcf_ttm(inputs: MetricInputs, *, prior: bool = False) -> Datum[FcfTtm]:
    """FCF（TTM）を組む（FCF Yield。Phase 3c-4。`prior=True` で前年TTM。3c-5 Task 4）。

    `_fcf_margin_metric` と同じ組み方（四半期の FCF を作ってから TTM にまとめる。
    TTM どうしを引かない）。⚠ `NotAcquired` を `Missing` より先に伝播する（`_combine`）。
    """
    operating_cash_flow = inputs.operating_cash_flow.prior_ttm if prior else inputs.operating_cash_flow.current_ttm
    capex = inputs.capex.prior_ttm if prior else inputs.capex.current_ttm
    blocked = _combine(operating_cash_flow, capex)
    if blocked is not None:
        return blocked
    if not isinstance(operating_cash_flow, Available) or not isinstance(capex, Available):
        raise ValueError("_combine を通過した入力が Available ではありません")
    fcf_quarters = build_fcf_quarters(
        operating_cash_flow.value.quarters, capex.value.quarters
    )
    if isinstance(fcf_quarters, Missing):
        return fcf_quarters
    return build_fcf_ttm(fcf_quarters)


def _current_ratio_metric(inputs: MetricInputs) -> MetricOutcome:
    """Current Ratio（最新四半期末の残高。TTM とは独立）。

    ⚠ `liabilities_current` が `Missing`（タグ不在など）のときは
    `classify_current_liabilities` を呼ばず、その `Missing` をそのまま返す
    （`needs_review` を新たに立てない）。根拠は正本 4-1-10-1章の表の1行目
    「`LiabilitiesCurrent` タグ自体が無い → `? データ不足`」で、
    **要確認が付くのは「0に見えるが所定条件を満たさない」ときだけ**。
    """
    assets_current = inputs.assets_current
    liabilities_current = inputs.liabilities_current
    # ⚠ total_assets は NotAcquired だけを見る（Missing は見ない）。
    # total_assets は Current Ratio の基準日の決定元なので、その「取得失敗」は
    # 「基準日が決まらなかった理由がまだ分からない」ことを意味し、前提そのものが
    # 崩れる（_select_latest_balance_end が fail-closed で打ち切った結果）。
    # 一方 total_assets の Missing（データ欠損）は、本番経路では基準日も None に
    # なるので、下の None チェックで自然に Missing になる。二重に見ない。
    # ⚠ 対称に書かないのは実装の都合ではなく、NotAcquired と Missing が
    # 意味的に別物だから（values.py の Datum 契約）
    na = propagate_not_acquired(inputs.total_assets)
    if na is not None:
        return na
    blocked = _combine(assets_current, liabilities_current)
    if blocked is not None:
        return blocked
    if inputs.adopted_accn is None or inputs.latest_balance_end is None:
        return Missing(MissingKind.DATA_INSUFFICIENT, "残高の基準日または採用accnが決まっていません")
    assert isinstance(assets_current, Available)
    assert isinstance(liabilities_current, Available)
    return current_ratio(
        assets_current=assets_current.value,
        liabilities_current=liabilities_current.value,
        adopted_accn=inputs.adopted_accn,
        quarter_end=inputs.latest_balance_end,
    )


def compute_metrics(inputs: MetricInputs) -> MetricSet:
    """9指標を計算する（純粋関数。HTTP・DB・ファイルを触らない）。

    ⚠ **軸へ集約しない。** 指標を9本返すところまで（正本 3-2章の集約は 3b-3）。
    """
    growth = {
        REVENUE_GROWTH: _revenue_growth_metric(inputs.revenue),
        OPERATING_INCOME_GROWTH: _operating_income_growth_metric(inputs.operating_income),
        EPS_GROWTH: _eps_growth_metric(inputs.eps_diluted),
    }
    profitability = {
        OPERATING_MARGIN: _operating_margin_metric(inputs),
        NET_MARGIN: _net_margin_metric(inputs),
        RETURN_ON_EQUITY: _roe_metric(inputs),
    }
    soundness = {
        EQUITY_RATIO: _equity_ratio_metric(inputs),
        FCF_MARGIN: _fcf_margin_metric(inputs),
        CURRENT_RATIO: _current_ratio_metric(inputs),
    }
    return MetricSet(growth=growth, profitability=profitability, soundness=soundness)


# --- 取得側（collect_inputs が呼ぶヘルパー） -----------------------------------


def collect_common_equity(
    provider: FactsProvider, *, balance_end: date, as_of: datetime
) -> Datum[CommonEquityValue]:
    """普通株主資本を1時点ぶん組み立てる（計画 Task 9「ROE 用の普通株主資本を
    組む手順」の2〜5）。

    ⚠ **用途は Red Flag「普通株主資本が0以下」と PBR**（設計 4-1-4-1「普通株主資本」節）。
    ROE の分母は 2026-09-23 に株主資本合計へ変更したので（計画
    docs/plans/2026-09-23-net-income-general-definition.md N1・N5）、
    `collect_inputs` はこの関数を呼ばない。src からの接続は未実装だが、供給元として残す。

    基準日（いつの日付の残高にするか）を決めるのは呼び出し側の責務なので、
    ここでは基準日 `balance_end` を受け取るだけにする。

    ⚠ `normalize_balance` の `ttm_end` には `balance_end` をそのまま渡す。
    キーワード名に引きずられて TTM へ従属させない（残高の基準日は TTM と
    独立に決める。計画 Task 9）。
    ⚠ 残高の取得経路は frames の1本だけ（companyconcept へのフォールバックは
    設計の完了条件14で撤去した）。ここから SEC を叩くことはない。
    """
    stockholders_equity = normalize_balance(
        "stockholders_equity", provider, ttm_end=balance_end, as_of=as_of
    )
    preferred_stock_value = normalize_balance(
        "preferred_stock_value", provider, ttm_end=balance_end, as_of=as_of
    )
    issued = normalize_balance(
        "preferred_shares_issued", provider, ttm_end=balance_end, as_of=as_of
    )
    authorized = normalize_balance(
        "preferred_shares_authorized", provider, ttm_end=balance_end, as_of=as_of
    )
    outstanding = normalize_balance(
        "preferred_shares_outstanding", provider, ttm_end=balance_end, as_of=as_of
    )

    # ⚠ NotAcquired の伝播を Missing の判定より先に行う（Task 9 の規則）。
    # 株主資本・優先株・根拠3タグのいずれかが NotAcquired なら、
    # derive_common_equity を呼ばずそのまま伝播する
    na = propagate_not_acquired(
        stockholders_equity, preferred_stock_value, issued, authorized, outstanding
    )
    if na is not None:
        return na
    # ⚠ NotAcquired は伝播済みで除外されている。derive_common_equity は
    # NotAcquired を受け取らない契約なので、ここで型を絞ってから渡す
    assert not isinstance(stockholders_equity, NotAcquired)
    assert not isinstance(preferred_stock_value, NotAcquired)
    assert not isinstance(issued, NotAcquired)
    assert not isinstance(authorized, NotAcquired)
    assert not isinstance(outstanding, NotAcquired)

    if isinstance(stockholders_equity, Missing):
        return stockholders_equity

    # 根拠3タグは取得できた分だけ PreferredEvidence へ積む（3タグ揃わなくても
    # _proves_preferred_zero は部分的な根拠で判定できる設計のため、個別の
    # Missing はここで握りつぶさず単に積まない）。
    # ⚠ tag / taxonomy はハードコードせず、正規化済みの値と SPECS から取る
    # （common_equity.py が指定する供給元）
    facts: list[PreferredShareFact] = []
    for name, datum in (
        ("preferred_shares_issued", issued),
        ("preferred_shares_authorized", authorized),
        ("preferred_shares_outstanding", outstanding),
    ):
        if isinstance(datum, Available):
            value = datum.value
            facts.append(
                PreferredShareFact(
                    tag=value.adopted_tag,
                    taxonomy=SPECS[name].taxonomy,
                    val=value.val,
                    accn=value.fact.accn,
                    end=value.end,
                    unit=value.fact.unit,
                )
            )
    evidence = PreferredEvidence(facts=tuple(facts))

    return derive_common_equity(stockholders_equity, preferred_stock_value, evidence)


def collect_red_flag_inputs(
    provider: FactsProvider, inputs: MetricInputs, *, as_of: datetime
) -> FinancialRedFlagInputs:
    """財務 Red Flag 5種の判定に要る入力（`FinancialRedFlagInputs`）を組む
    （3c-5 Task 4。正本 6-3章）。

    ⚠ `assess_financial_red_flags` の呼び出しはここでは行わない（判定は
    呼び出し側の責務。ここは `collect_inputs` が組んだ `MetricInputs` から、
    Red Flag 専用の追加取得（普通株主資本・長期負債）を足して束ねるだけ）。
    """
    common_equity: Datum[CommonEquityValue]
    if isinstance(inputs.total_assets, NotAcquired):
        # 基準日が決まらなかった原因が取得失敗かもしれない
        # （_current_ratio_metric・valuation_inputs.financial_snapshot と同じ判定）
        common_equity = inputs.total_assets
    elif inputs.latest_balance_end is None:
        common_equity = Missing(MissingKind.DATA_INSUFFICIENT, "残高の基準日が決まっていません")
    else:
        common_equity = collect_common_equity(
            provider, balance_end=inputs.latest_balance_end, as_of=as_of
        )

    long_term_debt: Datum[BalanceValue]
    if "long_term_debt" not in SPECS:
        # ⚠ 初版では減点に使わない（6-3-2章。risk.py の SUPPRESSED_KINDS）が、
        # 判定・記録用の取得はここで行う（範囲書4章）。SPECS 自体から消える
        # 将来の縮退にも備えて分岐しておく
        long_term_debt = Missing(
            MissingKind.DATA_INSUFFICIENT, "長期負債は初版非発動のため取得しない"
        )
    elif inputs.latest_balance_end is None:
        long_term_debt = Missing(MissingKind.DATA_INSUFFICIENT, "残高の基準日が決まっていません")
    else:
        long_term_debt = normalize_balance(
            "long_term_debt", provider, ttm_end=inputs.latest_balance_end, as_of=as_of
        )

    return FinancialRedFlagInputs(
        common_equity=common_equity,
        net_income_ttm=inputs.net_income.current_ttm,
        net_income_ttm_prior=inputs.net_income.prior_ttm,
        fcf_ttm=collect_fcf_ttm(inputs),
        fcf_ttm_prior=collect_fcf_ttm(inputs, prior=True),
        current_ratio=_current_ratio_metric(inputs),
        long_term_debt=long_term_debt,
        total_assets=inputs.total_assets,
    )


def _is_instant(fact: CandidateFact) -> bool:
    """その候補が時点値（残高）か（設計 6-0節）。

    期間の正本は `qtrs` だけ（B-2 で `CandidateFact.qtrs` は必須になったので、
    `start` との二本立ては畳んだ。`balances.py` の同名の関数と同じ流儀）。
    ⚠ **`start is None` で見てはならない。** 方式B（FSDS）の行は `start` が
    常に `None` なので、期間行（`qtrs>=1`）まで残高の候補に入る。
    """
    return fact.qtrs == 0


def _select_latest_balance_end(
    provider: FactsProvider, *, as_of: datetime
) -> tuple[date | None, str | None, Datum[BalanceValue]]:
    """残高の基準日（`latest_balance_end`）を、`total_assets` が採用できた
    最新の四半期末として決める（計画 Task 9「残高の基準日」）。

    ⚠ `normalize_balance` は基準日を引数（`ttm_end`）で受け取るだけで、
    基準日そのものを探す機能を持たない。そのため先に frames の instant 候補
    （`qtrs == 0` の行。設計 6-0節。旧 `start` が `None` の行の置き換え）から
    `end` の集合を集め、新しい日付から順に
    `normalize_balance("total_assets", ...)` を試して、最初に `Available` に
    なった日を採用する（`select_balance` の同日一致判定をそのまま利用する）。
    ⚠ **TTM とは独立に決める**（TTM が1本も組めなくても、同日の残高が揃えば
    自己資本比率・Current Ratio は計算できる。正本 4-4章）。

    ⚠ `select_balance` は候補列を選別する純粋関数なので（companyconcept
    フォールバックは設計の完了条件14で撤去した）、実際には `Available` か
    `Missing` にしかならない。それでも `normalize_balance` の戻り値型には
    取得失敗（`NotAcquired`）が残るので、**`Missing` とは扱いを分ける**:
    `NotAcquired` が返った時点で探索を打ち切り、その `NotAcquired` をそのまま返す
    （`normalize_period_metric` の先例と同じ。`normalize.py` 367行付近の
    docstring）。⚠ **下位（古い）日付へ進んではならない。** 進むと「取得できて
    いれば新しい日が採用されたはず」という可能性が消え、取得失敗がデータ欠損と
    同じ効果になる（正本 4-4章の「最新利用可能四半期末」に反する）。
    """
    spec = SPECS["total_assets"]
    # ⚠ **候補日を集めるのに第1タグしか見ていない。** `total_assets` の
    # `tag_priority` が現状 `("Assets",)` の1本だけなので今は等価だが、
    # **タグが増えたらここが黙って第2順位を見落とす**（採用は
    # `normalize_balance` が優先順どおり行うので、抜けるのは「候補日の集合」だけ）。
    # 増やすときは `tag_priority` 全体から `end` を集める形へ直すこと
    tag = spec.tag_priority[0]
    candidates = [
        c for c in provider.candidates(taxonomy=spec.taxonomy, tag=tag, unit=spec.unit)
        if _is_instant(c)
        # ⚠ taxonomy / tag / unit の絞り込みは `candidates` の契約（Provider が
        # SQL の where で絞る。B-2 の計画 D1）。ここで重ねない——重ねると契約
        # 違反の Provider を黙って通してしまう
    ]
    ends = sorted({c.end for c in candidates}, reverse=True)

    last: Datum[BalanceValue] = Missing(
        MissingKind.DATA_INSUFFICIENT, "total_assetsのinstant候補がありません"
    )
    for end in ends:
        result = normalize_balance("total_assets", provider, ttm_end=end, as_of=as_of)
        if isinstance(result, NotAcquired):
            # ⚠ 取得失敗はタグ・日付の打ち切りに使わない（normalize.py の
            # normalize_period_metric と同じ規則）。ここで古い日付へ進むと、
            # 「取得できていれば新しい日が採用されたはず」という可能性が消え、
            # 取得失敗がデータ欠損と同じ効果になる（正本 4-4章に反する）。
            # 探索を打ち切り、この NotAcquired をそのまま返す
            return None, None, result
        last = result
        if isinstance(result, Available):
            return end, result.value.fact.accn, result

    # どの候補日でも total_assets が採用できなかった（basis 日が決まらない）
    return None, None, last


def _period_metric_fye_unknown(name: str) -> NormalizedPeriodMetric:
    """`fye_month` が決まらないときの期間指標（計画 D6）。

    ⚠ 推測で 12 を当てず「データ不足」にする（設計 12-7-2 (1)(A) と同じ扱い）。
    """
    unavailable = Missing(MissingKind.DATA_INSUFFICIENT, "fye_month_unknown")
    return NormalizedPeriodMetric(
        metric=name, adopted_tag=None,
        current_ttm=unavailable, prior_ttm=unavailable,
        window_comparable=None,
    )


def _fy_metric_fye_unknown(name: str) -> NormalizedFyMetric:
    """`fye_month` が決まらないときの FY 指標（計画 D6。同じく推測しない）。"""
    unavailable = Missing(MissingKind.DATA_INSUFFICIENT, "fye_month_unknown")
    return NormalizedFyMetric(
        metric=name, adopted_tag=None,
        latest_fy=unavailable, prior_fy=unavailable,
    )


def collect_inputs(
    provider: FactsProvider, *, as_of: datetime, fye_month: int | None
) -> MetricInputs:
    """`FactsProvider` から9指標ぶんの入力全体（`MetricInputs`）を組み立てる
    （計画 Task 9。取得側の入口。**これが 3b-2 の完了条件そのもの**）。

    ⚠ 取得だけを行い、`compute_metrics`（計算側）はここから呼ばない。

    ⚠ **`fye_month`（決算期末グリッドの月。1〜12）はキーワード必須で、既定値を
    置かない**（会社ごとの値なので、暗黙の 12 で埋めると12月決算以外の会社が
    静かに壊れる）。**ここが「`fye_month` が決まらない」を表現できる唯一の境界**で、
    `None` のときは `normalize_period_metric` / `normalize_fy_metric` を呼ばず、
    期間指標・FY 指標をすべて `Missing(DATA_INSUFFICIENT, "fye_month_unknown")`
    にする（計画 D6。下流の `normalize_*` は `int` のまま厳格に保ち、
    `int | None` を通さない）。
    ⚠ **残高（`normalize_balance`）は `fye_month` を取らない**ので、`None` でも
    従来どおり取りに行く（時点値にグリッド判定は要らない）。
    """
    if fye_month is None:
        revenue = _period_metric_fye_unknown("revenue")
        operating_income = _period_metric_fye_unknown("operating_income")
        net_income = _period_metric_fye_unknown("net_income")
        operating_cash_flow = _period_metric_fye_unknown("operating_cash_flow")
        capex = _period_metric_fye_unknown("capex")
        eps_diluted = _fy_metric_fye_unknown("eps_diluted")
    else:
        revenue = normalize_period_metric("revenue", provider, as_of=as_of, fye_month=fye_month)
        operating_income = normalize_period_metric(
            "operating_income", provider, as_of=as_of, fye_month=fye_month
        )
        net_income = normalize_period_metric(
            "net_income", provider, as_of=as_of, fye_month=fye_month
        )
        operating_cash_flow = normalize_period_metric(
            "operating_cash_flow", provider, as_of=as_of, fye_month=fye_month
        )
        capex = normalize_period_metric("capex", provider, as_of=as_of, fye_month=fye_month)
        eps_diluted = normalize_fy_metric(
            "eps_diluted", provider, as_of=as_of, fye_month=fye_month
        )

    latest_balance_end, adopted_accn, total_assets = _select_latest_balance_end(
        provider, as_of=as_of
    )
    if latest_balance_end is None:
        # 基準日が決まらないので、他の残高も同じ日で取りに行けない
        # （計画「総資産が取れず基準日が決まらないときは None」）
        basis_unavailable: Datum[BalanceValue] = Missing(
            MissingKind.DATA_INSUFFICIENT, "残高の基準日（total_assets）が決まっていません"
        )
        stockholders_equity: Datum[BalanceValue] = basis_unavailable
        assets_current: Datum[BalanceValue] = basis_unavailable
        liabilities_current: Datum[BalanceValue] = basis_unavailable
    else:
        stockholders_equity = normalize_balance(
            "stockholders_equity", provider, ttm_end=latest_balance_end, as_of=as_of
        )
        assets_current = normalize_balance(
            "assets_current", provider, ttm_end=latest_balance_end, as_of=as_of
        )
        liabilities_current = normalize_balance(
            "liabilities_current", provider, ttm_end=latest_balance_end, as_of=as_of
        )

    # ROE 用の株主資本合計（期首・期末）の基準日は net_income の TTM から決める
    # （計画 N4。基準日の決め方は旧「ROE 用の普通株主資本を組む手順」の1のまま）。
    # ⚠ TTM が組めない（Missing・NotAcquired どちらでも）ときは opening/closing を
    # Missing にするが、これは net_income.current_ttm 自身を Missing へ
    # 化けさせるのではない（その値は下でそのまま MetricInputs.net_income へ
    # 渡す）。current_ttm が NotAcquired なら、`_roe_metric` の
    # `propagate_not_acquired(net_income_ttm, opening, closing)` が
    # net_income_ttm 側を見て検出するので、ここで opening/closing を Missing に
    # しても伝播は壊れない
    current_ttm = net_income.current_ttm
    if isinstance(current_ttm, Available):
        ttm_value = current_ttm.value
        closing_end = ttm_value.quarters[-1].end
        opening_end = previous_quarter_end(ttm_value)
        # ⚠ ttm_end には期首・期末の基準日をそのまま渡す（キーワード名に
        # 引きずられて TTM へ従属させない）
        opening_stockholders_equity = normalize_balance(
            "stockholders_equity", provider, ttm_end=opening_end, as_of=as_of
        )
        closing_stockholders_equity = normalize_balance(
            "stockholders_equity", provider, ttm_end=closing_end, as_of=as_of
        )
    else:
        equity_unavailable: Datum[BalanceValue] = Missing(
            MissingKind.DATA_INSUFFICIENT,
            "net_incomeのTTMが組めないため株主資本の基準日が決まりません",
        )
        opening_stockholders_equity = equity_unavailable
        closing_stockholders_equity = equity_unavailable

    return MetricInputs(
        revenue=revenue,
        operating_income=operating_income,
        net_income=net_income,
        operating_cash_flow=operating_cash_flow,
        capex=capex,
        eps_diluted=eps_diluted,
        stockholders_equity=stockholders_equity,
        total_assets=total_assets,
        assets_current=assets_current,
        liabilities_current=liabilities_current,
        opening_stockholders_equity=opening_stockholders_equity,
        closing_stockholders_equity=closing_stockholders_equity,
        latest_balance_end=latest_balance_end,
        adopted_accn=adopted_accn,
    )
