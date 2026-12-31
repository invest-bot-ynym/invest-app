"""業績推移の表示モデル（3d-3 Task 4。計画 `docs/plans/2026-09-24-3d3-financial-trends.md`）。

`src/scoring/fy_series.py` が組んだ4指標の FY 時系列を、銘柄詳細の
「業績の推移」節が使う文字列・グラフ（`Markup`）・数値表へ組み替えるだけの純粋関数。
DB もテンプレートも触らない。このモジュールで `Markup` を新しく作らない
（`render_signed_bar_chart` が返したものをそのまま渡す）。
"""

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction

from markupsafe import Markup

from src.charts.signed_bar_chart import SignedBarDatum, render_signed_bar_chart
from src.scoring.earning_power import EarningPower
from src.scoring.fy_series import (
    REASON_NO_FYE,
    REASON_NO_OPERATING_INCOME,
    REASON_NO_PAIR,
    REASON_TOO_FEW,
    FinancialTrends,
    FySeries,
)
from src.view import format as fmt
from src.view.earning_power import EarningPowerView, build_earning_power
from src.view.valuation import ValuationView

_LEAD = "年ごとの決算を最大 5 期。金額は米ドル"
_ROWS_NOTE = "修正された決算は、修正後の値です。図の金額の目盛りは億ドル"
_ETF_TEXT = "ETF には企業の業績（売上・利益）を当てません。"
_NO_DATA_NOTE = "? データ不足（この銘柄の財務データがありません）"
_NO_TAG_TEXT = "採用タグ: なし"

_TITLE_REVENUE = "売上高"
_TITLE_MARGIN = "営業利益率"
_TITLE_EPS = "1 株利益"
_TITLE_FCF = "フリーキャッシュフロー"

_NOTE_BY_REASON = {
    REASON_NO_FYE: "? データ不足（決算期末を決められません）",
    REASON_TOO_FEW: "? データ不足（通年の決算が2期分ありません）",
    REASON_NO_PAIR: "? データ不足（営業CFと設備投資の期末が一致する年がありません）",
    REASON_NO_OPERATING_INCOME: "? データ不足（営業利益が通年で2期分報告されていません）",
}
# missing_reason が無いのに値が1つも無いケース（営業利益率で、営業利益のタグは
# 決まったが売上の期末と1つも一致しない・売上が正の期がない場合）の文言。
# ⚠ 営業利益そのものが無い場合は REASON_NO_OPERATING_INCOME の文になる（ここには来ない）
_FALLBACK_NO_VALUES_NOTE = "? データ不足（売上が正で営業利益と期末が一致する年がありません）"


@dataclass(frozen=True)
class FinancialRowView:
    """業績推移の数値表1行（新しい順）。"""

    period_text: str      # fiscal_period(end)
    value_text: str       # 値が無ければ "?"


@dataclass(frozen=True)
class FinancialChartView:
    """業績推移の指標1つ分（売上・営業利益率・EPS・FCF のどれか）。"""

    title: str             # "売上高" / "営業利益率" / "1 株利益" / "フリーキャッシュフロー"
    svg: Markup | None
    note: str | None       # 描けないときの理由の文
    rows: tuple[FinancialRowView, ...]   # 新しい順
    tag_text: str          # "採用タグ: Revenues"。決まらなければ "採用タグ: なし"


@dataclass(frozen=True)
class FinancialTrendsView:
    """「業績の推移」節に渡す一式。"""

    charts: tuple[FinancialChartView, ...]   # ETF のときは空
    lead: str
    etf_text: str | None
    earning: EarningPowerView | None = None  # 稼ぐ力と借金。ETF と、決算の無い銘柄は None
    valuation: ValuationView | None = None  # 値段の高さ。値も、出せない理由も無い銘柄は None
    rows_note: str = _ROWS_NOTE  # 数値の表の前に添える文

    @property
    def shared_note(self) -> str | None:
        """どの指標も同じ理由で描けないときの、1 回だけ出す理由。"""
        notes = {chart.note for chart in self.charts if chart.svg is None}
        if len(notes) != 1 or any(chart.svg or chart.rows for chart in self.charts):
            return None
        return notes.pop()


def build_financial_trends(
    trends: FinancialTrends | None,
    *,
    is_etf: bool,
    earning: EarningPower | None = None,
    valuation: ValuationView | None = None,
) -> FinancialTrendsView:
    """FinancialTrends（無ければ None）から「業績の推移」節の一式を組み立てる。"""
    if is_etf:
        return FinancialTrendsView(charts=(), lead=_LEAD, etf_text=_ETF_TEXT)

    if trends is None:
        charts = tuple(
            FinancialChartView(title=title, svg=None, note=_NO_DATA_NOTE, rows=(), tag_text=_NO_TAG_TEXT)
            for title in (_TITLE_REVENUE, _TITLE_MARGIN, _TITLE_EPS, _TITLE_FCF)
        )
        return FinancialTrendsView(charts=charts, lead=_LEAD, etf_text=None)

    charts = (
        _build_chart(_TITLE_REVENUE, trends.revenue, chart_value_text=_oku_text, row_value_text=_money_text),
        _build_chart(_TITLE_MARGIN, trends.operating_margin, chart_value_text=_percent_text, row_value_text=_percent_text),
        _build_chart(_TITLE_EPS, trends.eps_diluted, chart_value_text=_money_text, row_value_text=_money_text),
        _build_chart(_TITLE_FCF, trends.fcf, chart_value_text=_oku_text, row_value_text=_money_text),
    )
    return FinancialTrendsView(
        charts=charts,
        lead=_LEAD,
        etf_text=None,
        earning=None if earning is None else build_earning_power(earning),
        valuation=valuation,
    )


def _build_chart(
    title: str,
    series: FySeries,
    *,
    chart_value_text: Callable[[Fraction], str],
    row_value_text: Callable[[Fraction], str],
) -> FinancialChartView:
    tag_text = "・".join(series.tags) if series.tags else "なし"
    tag_text = f"採用タグ: {tag_text}"

    rows = tuple(
        FinancialRowView(
            period_text=fmt.fiscal_period(point.end),
            value_text=row_value_text(point.value) if point.value is not None else "?",
        )
        for point in reversed(series.points)
    )

    has_value = any(point.value is not None for point in series.points)
    if not has_value:
        note = _NOTE_BY_REASON[series.missing_reason] if series.missing_reason else _FALLBACK_NO_VALUES_NOTE
        return FinancialChartView(title=title, svg=None, note=note, rows=rows, tag_text=tag_text)

    data = tuple(SignedBarDatum(label=str(point.end.year), value=point.value) for point in series.points)
    svg = render_signed_bar_chart(
        title=f"{title}（通年・最大5期）",
        desc=f"{title}の通年（FY）推移（最大5期）。数値は下の表にある",
        data=data,
        value_text=chart_value_text,
    )
    return FinancialChartView(title=title, svg=svg, note=None, rows=rows, tag_text=tag_text)


def _to_decimal(value: Fraction) -> Decimal:
    return Decimal(value.numerator) / Decimal(value.denominator)


def _oku_text(value: Fraction) -> str:
    return fmt.usd_oku(_to_decimal(value))


def _money_text(value: Fraction) -> str:
    return fmt.money(_to_decimal(value))


def _percent_text(value: Fraction) -> str:
    return fmt.percent(_to_decimal(value) * 100)
