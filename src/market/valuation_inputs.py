"""最新の価格 run から、バリュエーション指標の原値を組み立てる（Phase 3c-4）。

⚠ 保存しない（計画 V2）。⚠ 0〜100 変換はしない（V1。3c-5）。
⚠ 対象・評価日・終値は 3c-3 の結果を共有する（V3）。
"""

from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, time
from fractions import Fraction
from typing import TypeAlias

from sqlalchemy.orm import Session

from src.market.scoring_run import collect_financial_inputs
from src.market.shares_outstanding import (
    SharesAvailable,
    SharesResult,
    shares_outstanding_at,
)
from src.market.technical_inputs import (
    TechnicalInputs,
    TechnicalRun,
    technical_inputs_for_latest_run,
)
from src.scoring.metrics import collect_fcf_ttm
from src.scoring.valuation import (
    earnings_yield_pct,
    fcf_yield_pct,
    market_cap,
    pbr,
    per,
)
from src.scoring.values import Available, Datum, Missing, MissingKind, NotAcquired
from src.storage.models import Security

# 財務の評価時点＝評価日の 20:00 UTC（米国の引けより前。計画 V4）
FINANCIAL_AS_OF_TIME = time(20, 0)
REASON_NO_CIK = "CIK が無い"
METRIC_NAMES = ("market_cap", "earnings_yield_pct", "per", "fcf_yield_pct", "pbr")


@dataclass(frozen=True)
class FinancialSnapshot:
    """1社・1評価時点の財務の材料（実額。単位は USD、EPS は USD/株）。"""

    eps_fy: Datum[Fraction]  # Diluted EPS（直近FY）
    fcf_ttm: Datum[Fraction]  # FCF（TTM）
    stockholders_equity: Datum[Fraction]  # 株主資本合計（最新四半期末。F1）
    balance_end: date | None  # 株主資本合計の基準日


def financial_snapshot(session: Session, *, cik: int, as_of: datetime) -> FinancialSnapshot:
    """DB の財務データから材料を集める（計画 V5・V7）。"""
    provider, inputs = collect_financial_inputs(session, cik=cik, as_of=as_of)

    eps = inputs.eps_diluted.latest_fy
    eps_fy: Datum[Fraction] = (
        Available(Fraction(eps.value.val, eps.value.scale)) if isinstance(eps, Available) else eps
    )

    fcf = collect_fcf_ttm(inputs)
    fcf_ttm: Datum[Fraction] = (
        Available(Fraction(fcf.value.val, fcf.value.scale)) if isinstance(fcf, Available) else fcf
    )

    stockholders_equity: Datum[Fraction]
    if isinstance(inputs.total_assets, NotAcquired):
        # 基準日が決まらなかった原因が取得失敗かもしれない（_current_ratio_metric と同じ判定）
        stockholders_equity = inputs.total_assets
    elif inputs.latest_balance_end is None:
        stockholders_equity = Missing(MissingKind.DATA_INSUFFICIENT, "残高の基準日が決まっていません")
    else:
        # F1: collect_common_equity（優先株控除）を呼ばず、collect_inputs が最新四半期末で
        # 組んだ inputs.stockholders_equity（一般形。優先株を含む）をそのまま実額にする
        equity = inputs.stockholders_equity
        stockholders_equity = (
            Available(Fraction(equity.value.val, equity.value.scale))
            if isinstance(equity, Available)
            else equity
        )
    return FinancialSnapshot(
        eps_fy=eps_fy,
        fcf_ttm=fcf_ttm,
        stockholders_equity=stockholders_equity,
        balance_end=inputs.latest_balance_end,
    )


def _shares_datum(result: SharesResult) -> Datum[int]:
    if isinstance(result, SharesAvailable):
        return Available(result.val)
    return Missing(MissingKind.DATA_INSUFFICIENT, result.reason, needs_review=result.needs_review)


@dataclass(frozen=True)
class ValuationInputs:
    """1銘柄・1評価時点の原値（0〜100 へ変換する前）。"""

    security_id: int
    symbol: str
    evaluation_date: date
    close: Fraction
    shares_end: date | None  # 採用した発行済株式数の基準日（4-1-9章「株数の基準日も保存する」）
    balance_end: date | None  # 株主資本合計の基準日（F1）
    market_cap: Datum[Fraction]
    earnings_yield_pct: Datum[Fraction]
    per: Datum[Fraction]
    fcf_yield_pct: Datum[Fraction]
    pbr: Datum[Fraction]


@dataclass(frozen=True)
class ValuationUnavailable:
    security_id: int | None
    symbol: str
    reason: str  # 3c-3 の算出しない理由、または「CIK が無い」


ValuationResult: TypeAlias = ValuationInputs | ValuationUnavailable


@dataclass(frozen=True)
class ValuationRun:
    price_run_id: int
    evaluation_date: date
    results: tuple[ValuationResult, ...]


FinancialsFn = Callable[..., FinancialSnapshot]
SharesFn = Callable[..., SharesResult]


def valuation_inputs_for_latest_run(
    session: Session,
    *,
    financials: FinancialsFn = financial_snapshot,
    shares: SharesFn = shares_outstanding_at,
    technical: TechnicalRun | None = None,
) -> ValuationRun:
    """最新の完了した価格 run の全対象について原値を組み立てる（計画 V3〜V7）。

    `financials` / `shares` はテストで差し替えるための口（既定は DB から引く）。
    `technical` に計算済みの `TechnicalRun` を渡すと、`technical_inputs_for_latest_run`
    を呼ばずにそれを使う（3c-3 の計算を2回しないため。3c-5 計画 Task 5）。
    """
    technical_run = technical if technical is not None else technical_inputs_for_latest_run(session)
    evaluation_date = technical_run.evaluation_date
    as_of = datetime.combine(evaluation_date, FINANCIAL_AS_OF_TIME)
    results: list[ValuationResult] = []
    for item in technical_run.results:
        if not isinstance(item, TechnicalInputs):
            results.append(ValuationUnavailable(item.security_id, item.symbol, item.reason))
            continue
        security = session.get(Security, item.security_id)
        if security is None or security.cik is None:
            results.append(ValuationUnavailable(item.security_id, item.symbol, REASON_NO_CIK))
            continue
        snapshot = financials(session, cik=security.cik, as_of=as_of)
        shares_result = shares(session, security.cik, price_as_of=evaluation_date)
        cap = market_cap(item.close, _shares_datum(shares_result))
        results.append(
            ValuationInputs(
                security_id=item.security_id,
                symbol=item.symbol,
                evaluation_date=evaluation_date,
                close=item.close,
                shares_end=shares_result.end if isinstance(shares_result, SharesAvailable) else None,
                balance_end=snapshot.balance_end,
                market_cap=cap,
                earnings_yield_pct=earnings_yield_pct(snapshot.eps_fy, item.close),
                per=per(snapshot.eps_fy, item.close),
                fcf_yield_pct=fcf_yield_pct(snapshot.fcf_ttm, cap),
                pbr=pbr(snapshot.stockholders_equity, cap),
            )
        )
    return ValuationRun(
        price_run_id=technical_run.price_run_id,
        evaluation_date=evaluation_date,
        results=tuple(results),
    )


@dataclass(frozen=True)
class ValuationSummary:
    """件数だけの集計（実データの値は含めない）。"""

    price_run_id: int
    evaluation_date: date
    targets: int
    computed: int  # 原値を組み立てた銘柄
    unavailable: Mapping[str, int]  # 算出しない理由 → 件数
    # 指標 → {"available" | "data_insufficient" | "not_applicable" | "not_acquired" | ...: 件数}
    by_metric: Mapping[str, Mapping[str, int]]


def _state(datum: Datum[Fraction]) -> str:
    if isinstance(datum, Available):
        return "available"
    if isinstance(datum, NotAcquired):
        return "not_acquired"
    return datum.kind.value


def summarize_valuations(run: ValuationRun) -> ValuationSummary:
    inputs = [r for r in run.results if isinstance(r, ValuationInputs)]
    unavailable = Counter(r.reason for r in run.results if isinstance(r, ValuationUnavailable))
    by_metric = {
        name: dict(Counter(_state(getattr(r, name)) for r in inputs)) for name in METRIC_NAMES
    }
    return ValuationSummary(
        price_run_id=run.price_run_id,
        evaluation_date=run.evaluation_date,
        targets=len(run.results),
        computed=len(inputs),
        unavailable=dict(unavailable),
        by_metric=by_metric,
    )
