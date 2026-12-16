"""スコア計算バッチの組み立て（設計 market 3章）。

⚠ **このモジュールは計算ロジックを持たない。** 判定条件・式・しきい値はすべて
`src/scoring/` にある。ここがやるのは「どの順で呼ぶか」だけ（範囲書
docs/specs/2026-08-30-3b-implementation-scope.md の「3b-5 は新しい計算を含まない」）。

⚠ `src/scoring/` へ DB 依存を持ち込まないため、Provider の生成はここが行う。
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction

from sqlalchemy.orm import Session

from src.market.facts_provider import DbFactsProvider
from src.scoring.adopted import adopted_facts
from src.scoring.axis_score import AxisScore, compose_axis
from src.scoring.financial_red_flags import assess_financial_red_flags
from src.scoring.metric_score import (
    MetricScore,
    finalize_metric,
    prepare_metric,
    prepare_price_metric,
)
from src.scoring.metric_spec import GENERAL_COMPANY, METRIC_SPECS, Axis
from src.scoring.metrics import (
    MetricInputs,
    collect_inputs,
    collect_red_flag_inputs,
    compute_metrics,
)
from src.scoring.periods import grid_month, select_fye
from src.scoring.population import Entrant, assign_percentiles
from src.scoring.price_metrics import PRICE_METRICS
from src.scoring.radar_score import RadarScore, compute_radar_score
from src.scoring.red_flags import RedFlagAssessment, RedFlagKind, RedFlagOutcome
from src.scoring.risk import aggregate_risk
from src.scoring.rounding import round_half_up
from src.scoring.strategy_score import StrategyScore, compute_strategy_score
from src.scoring.strategy_spec import ScoreKind
from src.scoring.values import Datum
from src.storage.score_adoptions_repo import AdoptionRow
from src.storage.screening_scores_repo import ScoreRow
from src.storage.securities_repo import EligibleSecurity
from src.storage.submissions_repo import fye_sources

# F6: PBR だけセクター分類が無いことを画面へ残す（セクター内比較の原則からの
# フォールバック）。他の株価由来の指標は detail を持たない。
_PRICE_METRIC_DETAIL: Mapping[str, str] = {"pbr": "セクター不明のため市場全体比較"}


@dataclass(frozen=True)
class PreparedSecurity:
    """相対評価の前まで進んだ1銘柄ぶんの結果。

    ⚠ `metric_scores` は `finalize_metric` を通す前の状態。Percentile は
    母集団が揃ってからでないと決まらない（設計 5-2章）。
    """

    security: EligibleSecurity
    metric_scores: tuple[MetricScore, ...]
    # ⚠ 既定値を付けない（渡し忘れが「由来ゼロ件」として静かに通るため。D9）。
    adoptions: tuple[AdoptionRow, ...]
    # 財務 Red Flag 5件の判定結果（F7）。⚠ 既定値を付けない（渡し忘れの検出。D9 と同じ理由）。
    red_flags: tuple[RedFlagAssessment, ...]
    # `ROTATION_TREND_BREAK`（6-4章・9-3章。計画 Task 5）。⚠ 既定値を付けない（D9 と同じ理由）。
    rotation_trend_break: RedFlagOutcome


def resolve_fye_month(session: Session, *, cik: int, as_of: datetime) -> int | None:
    """決算期末グリッドの月（`fye_month`）を提出メタから決める（計画 D3。設計
    docs/specs/2026-09-19-fsds-import-design.md 10章・12-7-2 (2)）。

    ⚠ 既定値で 12 を当てない（12月決算以外の会社が静かに壊れる）。
    決まらなければ `None` を返す。呼び出し側はそれをそのまま `fye_month` に渡し、
    期間指標は「データ不足」になる（B-1 の D5）。

    ⚠ **`select_fye` の docstring は「`accepted` が最も新しい提出の `fye` を
    全行へ当ててはいけない」と警告しているが、ここは承知のうえで会社ごとに
    1つ選んでいる。**呼び出し元（`collect_inputs` 等）が受け取るのが会社単位の
    `fye_month` 1つだけで、行ごとに渡す口が無いため（計画 D3 の注意）。
    ⚠ **決算期を変更した企業では、変更前の年度も新しい決算月のグリッドで
    分類される。**行ごとの選択は B-4 以降で、この制限は Task 13 で
    `docs/DEVELOPMENT_STATUS.md` へ記録する。
    ⚠ **`as_of` による足切りは効いている**（`select_fye` の条件1）ので、
    過去時点のスコアへ `as_of` より後の提出が混じることは無い。
    """
    sources = fye_sources(session, cik=cik)
    latest_period = max((s.period for s in sources), default=None)
    fye = (
        select_fye(sources, row_end=latest_period, as_of=as_of)
        if latest_period is not None
        else None
    )
    return grid_month(fye) if fye is not None else None


def collect_financial_inputs(
    session: Session, *, cik: int, as_of: datetime
) -> tuple[DbFactsProvider, MetricInputs]:
    """1社ぶんの財務入力を評価時点 `as_of` で組み立てる（prepare_one と 3c-4 が共用）。

    provider も返す（3c-4 の普通株主資本 `collect_common_equity` が同じ provider を使うため）。
    """
    provider = DbFactsProvider(session, cik=cik)
    fye_month = resolve_fye_month(session, cik=cik, as_of=as_of)
    return provider, collect_inputs(provider, as_of=as_of, fye_month=fye_month)


def prepare_one(
    session: Session,
    security: EligibleSecurity,
    *,
    as_of: datetime,
    price_metrics: Mapping[str, Datum[Fraction]],
    rotation_trend_break: RedFlagOutcome,
) -> PreparedSecurity:
    """1銘柄ぶんの指標を計算し、相対評価の直前まで進める。

    `price_metrics` は `price_metric_inputs.PriceMetricSnapshot.metrics_for` が
    組んだ株価由来8指標（F5）。財務9指標の後ろへ `PRICE_METRICS` の順で積む。
    `rotation_trend_break` は `price_metric_inputs.PriceMetricSnapshot.trend_break_for`
    が組んだ `ROTATION_TREND_BREAK` の判定結果（9-3章。計画 Task 5）。
    """
    provider, inputs = collect_financial_inputs(session, cik=security.cik, as_of=as_of)
    metrics = compute_metrics(inputs)
    # ⚠ `MetricSet` は軸ごとの3つの dict で持つ（metrics.py:122-127）。
    # 指標名は dict のキーで、`METRIC_SPECS` のキーと一致する。
    # ⚠ スコアと由来は同じ `outcome` から作る（D9。`compute_metrics` を呼び直さない）。
    scores: list[MetricScore] = []
    adoptions: list[AdoptionRow] = []
    for axis_metrics in (metrics.growth, metrics.profitability, metrics.soundness):
        for name, outcome in axis_metrics.items():
            scores.append(
                prepare_metric(outcome, metric=name, scoring_profile=GENERAL_COMPANY)
            )
            adoptions.extend(
                AdoptionRow(
                    security_id=security.security_id,
                    metric=name,
                    tag=fact.tag,
                    unit=fact.unit,
                    accn=fact.accn,
                    start=fact.start,
                    end=fact.end,
                    qtrs=fact.qtrs,
                    acceptance=fact.acceptance,
                )
                for fact in adopted_facts(outcome)
            )
    # 株価由来8指標（F2）。由来（adoptions）は持たない（財務のような XBRL タグ選択が無い）
    for name in PRICE_METRICS:
        scores.append(
            prepare_price_metric(
                price_metrics[name],
                metric=name,
                scoring_profile=GENERAL_COMPANY,
                detail=_PRICE_METRIC_DETAIL.get(name, ""),
            )
        )
    # 財務 Red Flag 5件（F7）。`collect_financial_inputs` が返した provider を使い、
    # `collect_inputs` を呼び直さない（D9 と同じ理由）
    red_flag_inputs = collect_red_flag_inputs(provider, inputs, as_of=as_of)
    red_flags = assess_financial_red_flags(
        red_flag_inputs, scoring_profile=GENERAL_COMPANY
    )
    return PreparedSecurity(
        security=security,
        metric_scores=tuple(scores),
        adoptions=tuple(adoptions),
        red_flags=red_flags,
        rotation_trend_break=rotation_trend_break,
    )


@dataclass(frozen=True)
class ScoredSecurity:
    """軸合成まで終えた1銘柄。"""

    security: EligibleSecurity
    axes: dict[Axis, AxisScore]
    radar: RadarScore
    rotation: StrategyScore
    multibagger: StrategyScore


# 財務3軸だけ。Radar Score が使うのはこの3軸のみ（7-1章）。
_FINANCIAL_AXES = (Axis.GROWTH, Axis.PROFITABILITY, Axis.SOUNDNESS)

# 5軸すべて。Rotation / Multibagger の Base Score はこの5本をそろえて渡す（7-2章・7-3章）。
_ALL_AXES = (
    Axis.GROWTH,
    Axis.PROFITABILITY,
    Axis.SOUNDNESS,
    Axis.VALUATION,
    Axis.TECHNICAL,
)

# Radar 自体は使わないが、画面には5軸ぶんの内訳を出す（screen 3-5章）ための2軸。
_PRICE_AXES = (Axis.VALUATION, Axis.TECHNICAL)


def _find(scores: Sequence[MetricScore], metric: str) -> MetricScore:
    """指標名で1本引く。`prepare_one` は17指標（財務9＋株価8）を必ず全件返す。"""
    for s in scores:
        if s.metric == metric:
            return s
    raise ValueError(f"指標が見つからない: {metric}")


def score_population(
    prepared: Sequence[PreparedSecurity],
) -> tuple[ScoredSecurity, ...]:
    """母集団全体で相対評価を付け、軸・Radar・Rotation・Multibagger まで進める。

    ⚠ Percentile は母集団が揃ってからでないと決まらない（設計 5-2章）ので、
    1銘柄ずつでは呼べない。**全銘柄ぶんをまとめて渡すこと。**
    """
    # ⚠ `assign_percentiles` は**1指標ずつ**呼ぶ（population.py:34）。
    # 戻り値は `security_id`（文字列）をキーにした Percentile。
    # 母集団に入らないものはキーを持たない＝`finalize_metric` へ None を渡す。
    # ⚠ 同じ cik へ同じ Percentile を配る処理は population.py:64-81 が持つので、
    # ここでは何もしない（cik の食い違いで上がる ValueError も握りつぶさない）。
    percentiles: dict[str, dict[str, Fraction]] = {}
    for metric in METRIC_SPECS:
        percentiles[metric] = assign_percentiles(
            [
                Entrant(
                    security_id=str(p.security.security_id),
                    cik=str(p.security.cik),
                    prepared=_find(p.metric_scores, metric),
                )
                for p in prepared
            ],
            metric=metric,
        )

    scored = []
    for p in prepared:
        key = str(p.security.security_id)
        finalized = tuple(
            finalize_metric(s, percentile=percentiles[s.metric].get(key))
            for s in p.metric_scores
        )
        axes = {
            axis: compose_axis(
                [s for s in finalized if METRIC_SPECS[s.metric].axis is axis],
                axis=axis,
            )
            for axis in _ALL_AXES
        }
        radar = compute_radar_score([axes[axis] for axis in _FINANCIAL_AXES])

        # F7 / 3c-6: Rotation には `prepare_one` が組んだ ROTATION_TREND_BREAK
        # の判定結果（9-3章）、Multibagger には MULTIBAGGER_THESIS_BROKEN を
        # NOT_ASSESSED（Thesis はまだ無い。6-5-1章）で足して Risk 減点を作る。
        rotation_assessments = p.red_flags + (
            RedFlagAssessment(RedFlagKind.ROTATION_TREND_BREAK, p.rotation_trend_break),
        )
        multibagger_assessments = p.red_flags + (
            RedFlagAssessment(
                RedFlagKind.MULTIBAGGER_THESIS_BROKEN, RedFlagOutcome.NOT_ASSESSED
            ),
        )
        rotation_risk = aggregate_risk(
            rotation_assessments, score_kind=ScoreKind.ROTATION
        )
        multibagger_risk = aggregate_risk(
            multibagger_assessments, score_kind=ScoreKind.MULTIBAGGER
        )
        all_axes = list(axes.values())
        rotation = compute_strategy_score(
            all_axes, score_kind=ScoreKind.ROTATION, risk=rotation_risk
        )
        multibagger = compute_strategy_score(
            all_axes, score_kind=ScoreKind.MULTIBAGGER, risk=multibagger_risk
        )
        scored.append(
            ScoredSecurity(
                security=p.security,
                axes=axes,
                radar=radar,
                rotation=rotation,
                multibagger=multibagger,
            )
        )
    return tuple(scored)


def _radar_price_axis_reasons(
    axes: Mapping[Axis, AxisScore],
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """Radar 行の3タプルへ足す、価格2軸ぶんの該当。

    ⚠ Radar Score 自体はバリュエーション・Technical を使わない（7-1章）が、
    画面には5軸ぶんの内訳を出すため、この2軸が欠けているときも「欠けている」と
    示す。振り分けの優先順位は `compose_base_score` と同じ
    （out_of_scope > not_acquired > insufficient。1軸内で複数の状態を同時に
    持つことは無い分岐なので、ここでも同じ優先順位で1本のタプルへ入れる）。
    """
    insufficient: list[str] = []
    not_acquired: list[str] = []
    out_of_scope: list[str] = []
    for axis in _PRICE_AXES:
        axis_score = axes[axis]
        if axis_score.score is not None:
            continue
        if axis_score.out_of_scope:
            out_of_scope.append(axis.value)
        elif axis_score.not_acquired:
            not_acquired.append(axis.value)
        else:
            insufficient.append(axis.value)
    return tuple(insufficient), tuple(not_acquired), tuple(out_of_scope)


def to_score_rows(scored: Sequence[ScoredSecurity]) -> tuple[ScoreRow, ...]:
    """保存用の行へ変換する。1銘柄につき radar・rotation・multibagger の3行。

    ⚠ 5軸の表示用整数はどの行にも入れる（画面で5軸の内訳を並べるため）。
    Radar 行だけは Base Score・Risk 減点を持たない（Radar は財務3軸だけで
    合成し、Red Flag を使わない。7-1章）ので `risk_total=0` とし、欠損軸の
    3タプルは `radar.base`（財務3軸ぶん）へ `_radar_price_axis_reasons`
    （価格2軸ぶん）を足して作る。Rotation / Multibagger 行はそれぞれの
    `StrategyScore.base` と `.risk.total` をそのまま使う。
    """
    rows: list[ScoreRow] = []
    for s in scored:
        # 軸スコアは表示用の整数で保存する（丸め前を残すのは Base Score だけ。
        # 7-5章）。⚠ 丸めは `round_half_up`。組み込みの `round()` は偶数丸め
        axis_value = {
            axis.value: (
                round_half_up(score.score) if score.score is not None else None
            )
            for axis, score in s.axes.items()
        }

        radar_base = s.radar.base
        extra_insufficient, extra_not_acquired, extra_out_of_scope = (
            _radar_price_axis_reasons(s.axes)
        )
        rows.append(
            ScoreRow(
                security_id=s.security.security_id,
                cik=s.security.cik,
                symbol=s.security.symbol,
                name=s.security.name,
                score_kind="radar",
                status=radar_base.status.value,
                final=s.radar.final,
                base=radar_base.value,
                risk_total=0,
                growth_score=axis_value.get("growth"),
                profitability_score=axis_value.get("profitability"),
                soundness_score=axis_value.get("soundness"),
                valuation_score=axis_value.get("valuation"),
                technical_score=axis_value.get("technical"),
                insufficient_axes=tuple(
                    sorted(
                        {a.value for a in radar_base.insufficient_axes}
                        | set(extra_insufficient)
                    )
                ),
                not_acquired_axes=tuple(
                    sorted(
                        {a.value for a in radar_base.not_acquired_axes}
                        | set(extra_not_acquired)
                    )
                ),
                out_of_scope_axes=tuple(
                    sorted(
                        {a.value for a in radar_base.out_of_scope_axes}
                        | set(extra_out_of_scope)
                    )
                ),
            )
        )

        for score_kind, strategy in (
            ("rotation", s.rotation),
            ("multibagger", s.multibagger),
        ):
            base = strategy.base
            rows.append(
                ScoreRow(
                    security_id=s.security.security_id,
                    cik=s.security.cik,
                    symbol=s.security.symbol,
                    name=s.security.name,
                    score_kind=score_kind,
                    status=base.status.value,
                    final=strategy.final,
                    base=base.value,
                    risk_total=strategy.risk.total,
                    growth_score=axis_value.get("growth"),
                    profitability_score=axis_value.get("profitability"),
                    soundness_score=axis_value.get("soundness"),
                    valuation_score=axis_value.get("valuation"),
                    technical_score=axis_value.get("technical"),
                    insufficient_axes=tuple(
                        a.value for a in base.insufficient_axes
                    ),
                    not_acquired_axes=tuple(
                        a.value for a in base.not_acquired_axes
                    ),
                    out_of_scope_axes=tuple(
                        a.value for a in base.out_of_scope_axes
                    ),
                )
            )
    return tuple(rows)
