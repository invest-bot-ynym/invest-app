"""銘柄の詳細に出す株価の図の組み立て。

`src/charts/` が作った `PriceChart`（SVG は `Markup`）を、期間の帯・注記・数値の表の文字列に
組み替えるだけの純粋関数。DB もテンプレートも触らない。線の名前と値は図の右端に直接書くので、凡例は無い。
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from fractions import Fraction
from urllib.parse import quote

from markupsafe import Markup

from src.charts.period import ChartPeriod
from src.charts.price_chart import Marker, PricePoint, RefLine, render_price_chart
from src.charts.types import PriceBarInput
from src.market.chart_series import PRUNED_NOTE
from src.view import format as fmt


@dataclass(frozen=True)
class PeriodChipView:
    """期間の帯の 1 つ（`macros/parts.html` の `pick` に渡す形）。"""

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
    """詳細画面に渡す図の一式。

    `price_notes` は、株価が無いときの注記（`PRUNED_NOTE`）と `PriceChart.note` を並べたもの
    （どちらも無ければ空）。
    """

    period_chips: tuple[PeriodChipView, ...]
    price_svg: Markup | None
    price_notes: tuple[str, ...]
    price_rows: tuple[PriceRowView, ...]


def build_price_charts(
    *,
    ticker: str,
    period: ChartPeriod,
    bars: tuple[PriceBarInput, ...] | None,
    lines: Sequence[RefLine],
    start_date: date | None,
    earnings_date: date | None,
) -> PriceChartsView:
    """`lines` は横の線、`start_date` は買った日。"""
    markers: list[Marker] = []
    if start_date is not None:
        markers.append(Marker(start_date, "購入"))
    if earnings_date is not None:
        markers.append(Marker(earnings_date, "決算"))

    price_svg: Markup | None = None
    price_notes: tuple[str, ...] = (PRUNED_NOTE,)
    price_rows: tuple[PriceRowView, ...] = ()
    if bars is not None:
        chart = render_price_chart(
            ticker=ticker, bars=bars, period=period, lines=lines, markers=markers
        )
        price_svg = chart.svg
        price_notes = () if chart.note is None else (chart.note,)
        # 新しい順。先頭と違う年の行にだけ年を付ける
        price_rows = tuple(_price_row(point, year=chart.rows[0].day.year) for point in chart.rows)

    return PriceChartsView(
        period_chips=tuple(
            PeriodChipView(
                key=option.key,
                label=option.label,
                href=f"/holdings/{quote(ticker, safe='')}?period={option.key}",
                is_current=option is period,
            )
            for option in ChartPeriod
        ),
        price_svg=price_svg,
        price_notes=price_notes,
        price_rows=price_rows,
    )


def _price_row(point: PricePoint, *, year: int) -> PriceRowView:
    return PriceRowView(
        date_text=fmt.slash_day(point.day, year=year),
        close_text=_money(point.close),
        sma50_text=_money(point.sma50) if point.sma50 is not None else "?",
        sma200_text=_money(point.sma200) if point.sma200 is not None else "?",
        volume_text=f"{point.volume:,}" if point.volume is not None else "?",
    )


def _money(value: Fraction) -> str:
    return fmt.money(Decimal(value.numerator) / Decimal(value.denominator))
