"""FY の時系列（3d-3 Task 1。純粋関数。計画 2026-09-24-3d3-financial-trends.md）。

`normalize_fy_metric` と `select_fy_facts` を共有し、直近2期ではなく
「出せるだけの FY」を時系列として返す（業績推移・汎用の銘柄詳細で使う）。

- 数値の計算はすべて `Fraction`（丸めるのは表示側だけ。Global Constraints）
- FY だけ・1指標1タグ（`fix_tag` の優先順で FY が2本以上揃う最初のタグ）
- このパッケージ（src/scoring/）は純粋ロジックだけを置く。HTTP・DB・ファイルを import しない
"""

from dataclasses import dataclass
from datetime import date, datetime
from fractions import Fraction

from src.scoring.normalize import FactsProvider, select_fy_facts
from src.scoring.point_in_time import CandidateFact
from src.scoring.tag_selection import SPECS, fix_tag


@dataclass(frozen=True)
class FyPoint:
    end: date
    value: Fraction | None          # None = その年は出せない（K2）


@dataclass(frozen=True)
class FySeries:
    metric: str                      # "revenue" / "operating_margin" / "eps_diluted" / "fcf"
    tags: tuple[str, ...]            # 採用したタグ（2つの値から作る指標は両方。決まらなければ空）
    points: tuple[FyPoint, ...]      # end 昇順・最大5本
    missing_reason: str | None       # points を出せないときの理由（下記の定数のどれか）


@dataclass(frozen=True)
class FinancialTrends:
    revenue: FySeries
    operating_margin: FySeries
    eps_diluted: FySeries
    fcf: FySeries


MAX_POINTS = 5
REASON_NO_FYE = "fye_unknown"                 # fye_month が決まらない
REASON_TOO_FEW = "fewer_than_two_fy"          # どのタグでも FY が2本揃わない
REASON_NO_PAIR = "no_matching_period"         # 2つの値の期末が1つも一致しない（FCF）
# 売上は揃うが、営業利益がどのタグでも FY 2本に届かない（営業利益率）。
# ⚠ REASON_TOO_FEW と分ける。「通年の決算が2期分ない」と出すと、売上が5期並んでいる
# 画面で理由が食い違う（2026-09-24 の実行確認。営業利益を報告しない会社で起きた）
REASON_NO_OPERATING_INCOME = "no_operating_income"


def fy_values(
    name: str, provider: FactsProvider, *, as_of: datetime, fye_month: int,
) -> tuple[str | None, tuple[FyPoint, ...]]:
    """指標1つの FY。タグは fix_tag（FY が2本以上）。点は全期間（切らない）。"""
    spec = SPECS[name]

    def facts_for(tag: str) -> list[CandidateFact]:
        return select_fy_facts(provider, spec, tag, as_of=as_of, fye_month=fye_month)

    tag = fix_tag(spec, can_build=lambda t: len(facts_for(t)) >= 2)
    if tag is None:
        return None, ()

    points = tuple(
        FyPoint(end=fact.end, value=Fraction(fact.val, fact.scale))
        for fact in facts_for(tag)
    )
    return tag, points


def _single_tag_series(
    metric: str, tag: str | None, points_all: tuple[FyPoint, ...],
) -> FySeries:
    """1タグで組む指標（revenue / eps_diluted）を、新しい `MAX_POINTS` 本へ切る。"""
    if tag is None:
        return FySeries(metric=metric, tags=(), points=(), missing_reason=REASON_TOO_FEW)
    return FySeries(
        metric=metric, tags=(tag,), points=points_all[-MAX_POINTS:], missing_reason=None,
    )


def _operating_margin(
    provider: FactsProvider, *, as_of: datetime, fye_month: int,
    revenue_tag: str | None, revenue_axis: tuple[FyPoint, ...],
) -> FySeries:
    """K2: 売上の新しい5期の各期末について、同じ期末の営業利益があり、
    かつ売上が正のときだけ値を出す（それ以外は `None`）。
    """
    if revenue_tag is None or not revenue_axis:
        return FySeries(
            metric="operating_margin", tags=(), points=(), missing_reason=REASON_TOO_FEW,
        )

    oi_tag, oi_points_all = fy_values(
        "operating_income", provider, as_of=as_of, fye_month=fye_month,
    )
    if oi_tag is None:
        # 軸（売上の期末）は成立しているので points は出すが、値はすべて None
        points = tuple(FyPoint(end=p.end, value=None) for p in revenue_axis)
        return FySeries(
            metric="operating_margin", tags=(), points=points,
            missing_reason=REASON_NO_OPERATING_INCOME,
        )

    oi_by_end = {p.end: p.value for p in oi_points_all}
    margin_points: list[FyPoint] = []
    for rp in revenue_axis:
        oi_val = oi_by_end.get(rp.end)
        if oi_val is not None and rp.value is not None and rp.value > 0:
            margin_points.append(FyPoint(end=rp.end, value=oi_val / rp.value))
        else:
            margin_points.append(FyPoint(end=rp.end, value=None))
    return FySeries(
        metric="operating_margin", tags=(oi_tag, revenue_tag),
        points=tuple(margin_points), missing_reason=None,
    )


def _fcf(provider: FactsProvider, *, as_of: datetime, fye_month: int) -> FySeries:
    """K3: 営業CF と CapEx の期末が一致する年だけ。値 = 営業CF − |CapEx|
    （`fcf.py` の「支出額の正の絶対値へ正規化してから引く」と同じ規則）。
    一致する年の新しい `MAX_POINTS` 期。
    """
    ocf_tag, ocf_points = fy_values(
        "operating_cash_flow", provider, as_of=as_of, fye_month=fye_month,
    )
    capex_tag, capex_points = fy_values(
        "capex", provider, as_of=as_of, fye_month=fye_month,
    )
    if ocf_tag is None or capex_tag is None:
        return FySeries(metric="fcf", tags=(), points=(), missing_reason=REASON_TOO_FEW)

    capex_by_end = {p.end: p.value for p in capex_points if p.value is not None}
    matched: list[FyPoint] = []
    for op in ocf_points:
        capex_val = capex_by_end.get(op.end)
        if op.value is None or capex_val is None:
            continue
        matched.append(FyPoint(end=op.end, value=op.value - abs(capex_val)))
    if not matched:
        return FySeries(metric="fcf", tags=(), points=(), missing_reason=REASON_NO_PAIR)

    # ocf_points は end 昇順（fy_values → select_fy_facts）なので、絞り込んでも
    # 昇順のまま。新しい MAX_POINTS 本は末尾から切る
    return FySeries(
        metric="fcf", tags=(ocf_tag, capex_tag),
        points=tuple(matched[-MAX_POINTS:]), missing_reason=None,
    )


def financial_trends(
    provider: FactsProvider, *, as_of: datetime, fye_month: int | None,
) -> FinancialTrends:
    """4指標（売上・営業利益率・希薄化後EPS・FCF）の FY 時系列。"""
    if fye_month is None:
        def no_fye(metric: str) -> FySeries:
            return FySeries(
                metric=metric, tags=(), points=(), missing_reason=REASON_NO_FYE,
            )

        return FinancialTrends(
            revenue=no_fye("revenue"),
            operating_margin=no_fye("operating_margin"),
            eps_diluted=no_fye("eps_diluted"),
            fcf=no_fye("fcf"),
        )

    revenue_tag, revenue_points_all = fy_values(
        "revenue", provider, as_of=as_of, fye_month=fye_month,
    )
    revenue_series = _single_tag_series("revenue", revenue_tag, revenue_points_all)

    operating_margin = _operating_margin(
        provider, as_of=as_of, fye_month=fye_month,
        revenue_tag=revenue_tag, revenue_axis=revenue_series.points,
    )

    eps_tag, eps_points_all = fy_values(
        "eps_diluted", provider, as_of=as_of, fye_month=fye_month,
    )
    eps_series = _single_tag_series("eps_diluted", eps_tag, eps_points_all)

    fcf_series = _fcf(provider, as_of=as_of, fye_month=fye_month)

    return FinancialTrends(
        revenue=revenue_series, operating_margin=operating_margin,
        eps_diluted=eps_series, fcf=fcf_series,
    )
