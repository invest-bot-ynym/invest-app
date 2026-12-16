"""最新の価格 run から、銘柄ごとに株価由来の8指標の `Datum` を組む（Phase 3c-5 計画 F5）。

⚠ 保存しない（3c-3・3c-4 と同じ。原値から毎回同じ値が出る純粋な計算）。
⚠ 0〜100 への変換はしない（`prepare_price_metric` の担当）。
⚠ 価格 run が無い・完了していない・SPY が無いときも `ValueError` を外へ伝播させず、
`missing_reason` に理由を残してスコア run 自体は止めない（F5）。
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from fractions import Fraction

from sqlalchemy.orm import Session

from src.market.technical_inputs import (
    TechnicalInputs,
    TechnicalUnavailable,
    technical_inputs_for_latest_run,
)
from src.market.valuation_inputs import (
    ValuationInputs,
    ValuationUnavailable,
    valuation_inputs_for_latest_run,
)
from src.scoring.price_metrics import (
    PRICE_METRICS,
    macd_hist_pct,
    rsi_adjusted,
    trend_pct,
    volume_confirm_pct,
)
from src.scoring.red_flags import RedFlagOutcome
from src.scoring.values import Available, Datum, Missing, MissingKind

__all__ = ["PRICE_METRICS", "PriceMetricSnapshot", "load_price_metrics"]

REASON_NOT_IN_RUN = "価格の取得対象外"
REASON_NO_RS_ROTATION = "RS ローテーション統合の原値が無い"


def _all_missing(reason: str) -> dict[str, Datum[Fraction]]:
    return {name: Missing(MissingKind.DATA_INSUFFICIENT, reason) for name in PRICE_METRICS}


def _metrics_from(tech: TechnicalInputs, val: ValuationInputs) -> dict[str, Datum[Fraction]]:
    relative_strength: Datum[Fraction] = (
        Available(tech.rs_rotation)
        if tech.rs_rotation is not None
        else Missing(MissingKind.DATA_INSUFFICIENT, REASON_NO_RS_ROTATION)
    )
    return {
        "trend": trend_pct(tech.close, tech.sma50, tech.sma200),
        "relative_strength": relative_strength,
        "rsi": rsi_adjusted(tech.rsi14),
        "macd": macd_hist_pct(tech.macd.histogram if tech.macd is not None else None, tech.close),
        "volume": volume_confirm_pct(tech.avg_volume20, tech.avg_volume60, tech.close, tech.sma50),
        "earnings_yield": val.earnings_yield_pct,
        "fcf_yield": val.fcf_yield_pct,
        "pbr": val.pbr,
    }


def _trend_break_outcome(collapse: bool | None) -> RedFlagOutcome:
    if collapse is True:
        return RedFlagOutcome.TRIGGERED
    if collapse is False:
        return RedFlagOutcome.NOT_TRIGGERED
    return RedFlagOutcome.UNDETERMINED


@dataclass(frozen=True)
class PriceMetricSnapshot:
    """スコア run 1回分の、株価由来8指標のスナップショット（計画 Task 5）。

    `price_run_id` / `evaluation_date` は価格 run が無い・完了していないときは
    `None`（`missing_reason` に理由が入る。スコア run 自体は止めない）。
    """

    price_run_id: int | None
    evaluation_date: date | None
    by_security: Mapping[int, Mapping[str, Datum[Fraction]]]
    missing_reason: str
    # `ROTATION_TREND_BREAK`（6-4章・9-3章。計画 Task 5）。居ない銘柄・価格 run
    # 無し・`TechnicalUnavailable` はキーを持たない（`trend_break_for` が
    # `UNDETERMINED` を返す）。
    trend_break: Mapping[int, RedFlagOutcome] = field(default_factory=dict)

    def metrics_for(self, security_id: int) -> Mapping[str, Datum[Fraction]]:
        """居ない銘柄・算出しなかった銘柄は8指標とも `? データ不足`（F5）。"""
        metrics = self.by_security.get(security_id)
        if metrics is not None:
            return metrics
        return _all_missing(self.missing_reason or REASON_NOT_IN_RUN)

    def trend_break_for(self, security_id: int) -> RedFlagOutcome:
        """`ROTATION_TREND_BREAK` の判定結果（9-3章）。居ない銘柄は `UNDETERMINED`。"""
        return self.trend_break.get(security_id, RedFlagOutcome.UNDETERMINED)


def load_price_metrics(session: Session, *, security_id: int | None = None) -> PriceMetricSnapshot:
    """最新の価格 run から、銘柄ごとに8指標の `Datum` を組む（計画 Task 5）。

    `technical_inputs_for_latest_run` と `valuation_inputs_for_latest_run` を呼ぶ
    （3c-3 の計算を2回しないよう、計算済みの `TechnicalRun` を後者へ渡す）。
    `security_id` を渡すとその銘柄だけ計算する（プロンプト画面。C1 Task 0）。
    スコア run は全銘柄が要るので渡さない。
    `ValueError`（価格 run が無い・完了していない・SPY が無い）は捕まえて
    `price_run_id=None`・`missing_reason=str(exc)` にする（F5）。
    """
    try:
        technical = technical_inputs_for_latest_run(session, security_id=security_id)
        valuation = valuation_inputs_for_latest_run(session, technical=technical)
    except ValueError as exc:
        return PriceMetricSnapshot(
            price_run_id=None, evaluation_date=None, by_security={}, missing_reason=str(exc)
        )

    by_security: dict[int, Mapping[str, Datum[Fraction]]] = {}
    trend_break: dict[int, RedFlagOutcome] = {}
    for tech, val in zip(technical.results, valuation.results, strict=True):
        if isinstance(tech, TechnicalUnavailable):
            security_id = tech.security_id
            metrics = _all_missing(tech.reason)
        elif isinstance(val, ValuationUnavailable):
            security_id = tech.security_id
            metrics = _all_missing(val.reason)
        else:
            security_id = tech.security_id
            metrics = _metrics_from(tech, val)
        if security_id is not None:
            by_security[security_id] = metrics
            if not isinstance(tech, TechnicalUnavailable):
                trend_break[security_id] = _trend_break_outcome(tech.long_trend_collapse)

    return PriceMetricSnapshot(
        price_run_id=technical.price_run_id,
        evaluation_date=technical.evaluation_date,
        by_security=by_security,
        missing_reason="",
        trend_break=trend_break,
    )
