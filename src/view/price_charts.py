"""詳細画面に出す価格チャートの組み立て（計画 `docs/plans/2026-09-24-3d1-price-chart.md` Task 5、
設計 `docs/specs/2026-09-24-3d-charts-design.md` 3章・2-6章）。

`src/charts/` が作った `PriceChart`（SVG は `Markup`）を、期間チップ・凡例・数値表の文字列に
組み替えるだけの純粋関数。DB もテンプレートも触らない。
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from fractions import Fraction
from urllib.parse import quote

from markupsafe import Markup

from src.charts.period import ChartPeriod
from src.charts.price_chart import Marker, PricePoint, render_price_chart
from src.charts.types import PriceBarInput
from src.market.chart_series import PRUNED_NOTE
from src.view import format as fmt

_LEGEND_BASE: tuple[str, ...] = ("― 終値", "- - 50日線", "··· 200日線")


@dataclass(frozen=True)
class PeriodChipView:
    """期間チップ1つ。`partials/link_chips.html` がそのまま使える形
    （`group_label` はテンプレート側で「期間」を渡す）。"""

    key: str
    label: str
    href: str
    is_current: bool


@dataclass(frozen=True)
class PriceRowView:
    """価格の数値表1行（文字列だけ。書式はここで組む）。"""

    date_text: str
    close_text: str
    sma50_text: str
    sma200_text: str
    volume_text: str


@dataclass(frozen=True)
class PriceChartsView:
    """詳細画面に渡すチャート一式。

    `price_notes` は prune の注記（`PRUNED_NOTE`）と `PriceChart.note` を並べたもの
    （どちらも無ければ空）。
    """

    period_chips: tuple[PeriodChipView, ...]
    price_svg: Markup | None
    price_notes: tuple[str, ...]
    price_rows: tuple[PriceRowView, ...]
    legend: tuple[str, ...]


def build_price_charts(
    *,
    ticker: str,
    period: ChartPeriod,
    bars: tuple[PriceBarInput, ...] | None,
    lines: Sequence[tuple[str, Fraction]],
    start_date: date | None,
    earnings_date: date | None,
) -> PriceChartsView:
    """価格チャートを画面用に組み立てる（計画 H2〜H5）。`lines` は横の参照線（見出しと値）。"""
    markers: list[Marker] = []
    if start_date is not None:
        markers.append(Marker(start_date, "起点"))
    if earnings_date is not None:
        markers.append(Marker(earnings_date, "決算日"))

    price_svg: Markup | None
    price_notes: tuple[str, ...]
    price_rows: tuple[PriceRowView, ...]
    if bars is None:
        price_svg = None
        price_notes = (PRUNED_NOTE,)
        price_rows = ()
    else:
        price_chart = render_price_chart(
            ticker=ticker,
            bars=bars,
            period=period,
            lines=lines,
            markers=markers,
        )
        price_svg = price_chart.svg
        price_notes = (price_chart.note,) if price_chart.note is not None else ()
        price_rows = tuple(_price_row(point) for point in price_chart.rows)

    # 凡例は描いた図の説明なので、図が無いとき（prune 済み・2点未満）は出さない
    legend: tuple[str, ...] = ()
    if price_svg is not None:
        legend = (*_LEGEND_BASE, *(f"- - {label}" for label, _ in lines))

    period_chips = tuple(
        PeriodChipView(
            key=option.key,
            label=option.label,
            href=f"/holdings/{quote(ticker, safe='')}?period={option.key}",
            is_current=option is period,
        )
        for option in ChartPeriod
    )

    return PriceChartsView(
        period_chips=period_chips,
        price_svg=price_svg,
        price_notes=price_notes,
        price_rows=price_rows,
        legend=legend,
    )


def _price_row(point: PricePoint) -> PriceRowView:
    return PriceRowView(
        date_text=fmt.ymd(point.day),
        close_text=_money(point.close),
        sma50_text=_money(point.sma50) if point.sma50 is not None else "?",
        sma200_text=_money(point.sma200) if point.sma200 is not None else "?",
        volume_text=f"{point.volume:,}" if point.volume is not None else "?",
    )


def _money(value: Fraction) -> str:
    return fmt.money(Decimal(value.numerator) / Decimal(value.denominator))
