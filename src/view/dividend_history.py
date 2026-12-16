"""配当の受取の推移（月別・年別）の組み立て（計画
`docs/plans/2026-09-24-3d2-core-dividend.md` Task 3、設計
`docs/specs/2026-09-24-3d-charts-design.md` 4-2〜4-5章）。

`src/charts/bar_chart.py` が作った棒グラフ（SVG は `Markup`）を、ホームの
「受取の推移」節が使う文字列・数値表へ組み替えるだけの純粋関数。DB もテンプレートも触らない。
このモジュールで `Markup` を新しく作らない（`render_bar_chart` が返したものをそのまま渡す）。
"""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from fractions import Fraction

from markupsafe import Markup

from src.charts.bar_chart import BarDatum, render_bar_chart
from src.domain.types import DividendReceipt
from src.view import format as fmt

_MONTHS_BACK = 12
_YEARLY_NOTE_TOO_FEW = "年別は2年分たまってから表示します"


@dataclass(frozen=True)
class DividendRowView:
    """受取の推移の数値表1行（月別・新しい順）。"""

    period_text: str
    amount_text: str


@dataclass(frozen=True)
class DividendHistoryView:
    """ホームの「受取の推移」節に渡す一式。

    月別は対象の受取が0件でも12本の棒（値0）で必ず描けるので `monthly_svg` は
    `Markup | None` にしない。年別は2年分たまるまで `yearly_svg=None` になる。
    """

    monthly_svg: Markup
    yearly_svg: Markup | None
    yearly_note: str | None
    rows: tuple[DividendRowView, ...]


def build_dividend_history(
    receipts: Sequence[DividendReceipt], tickers: Collection[str], today: date
) -> DividendHistoryView:
    """月別12か月・年別（2年分以上）の受取推移を組み立てる（計画 Task 3）。"""
    targets = [
        receipt
        for receipt in receipts
        if receipt.ticker is not None and receipt.ticker in tickers and receipt.received_on <= today
    ]

    months = _months_back(today.year, today.month, _MONTHS_BACK)
    monthly_data = tuple(
        BarDatum(label=_month_label(year, month), value=_to_fraction(_sum_month(targets, year, month)))
        for year, month in months
    )
    first_month_text = f"{months[0][0]}-{months[0][1]:02d}"
    last_month_text = f"{months[-1][0]}-{months[-1][1]:02d}"
    monthly_svg = render_bar_chart(
        title="月別の受取（税引後・円）",
        desc=(
            f"{first_month_text} から {last_month_text} までの月ごとの受取（税引後・円）。"
            "数値は下の表にある"
        ),
        data=monthly_data,
        value_text=_yen_from_fraction,
    )

    rows = tuple(
        DividendRowView(
            period_text=f"{year}-{month:02d}",
            amount_text=fmt.yen(_sum_month(targets, year, month)),
        )
        for year, month in reversed(months)
    )

    first_year = min((receipt.received_on.year for receipt in targets), default=today.year)
    years = list(range(first_year, today.year + 1))
    yearly_svg: Markup | None
    yearly_note: str | None
    if len(years) < 2:
        yearly_svg = None
        yearly_note = _YEARLY_NOTE_TOO_FEW
    else:
        yearly_data = tuple(
            BarDatum(label=f"{year}年", value=_to_fraction(_sum_year(targets, year))) for year in years
        )
        yearly_svg = render_bar_chart(
            title="年別の受取（税引後・円）",
            desc=(
                f"{years[0]}年 から {years[-1]}年 までの年ごとの受取（税引後・円）。"
                "数値は下の表にある"
            ),
            data=yearly_data,
            value_text=_yen_from_fraction,
        )
        yearly_note = None

    return DividendHistoryView(
        monthly_svg=monthly_svg, yearly_svg=yearly_svg, yearly_note=yearly_note, rows=rows
    )


def _months_back(end_year: int, end_month: int, count: int) -> list[tuple[int, int]]:
    """`end_year`/`end_month` を含む直近 `count` か月を古い順で返す。"""
    months: list[tuple[int, int]] = []
    year, month = end_year, end_month
    for _ in range(count):
        months.append((year, month))
        month -= 1
        if month == 0:
            month = 12
            year -= 1
    months.reverse()
    return months


def _month_label(year: int, month: int) -> str:
    """棒の下の月の文字。1月も「1月」にする（`year` は使わない）。

    ⚠ 12本を 390px 幅に並べると1本あたり約25px しかなく、「2026/1」は隣の「2月」と重なった
    （2026-09-24 の実行確認で発見）。年は同じ図の下の数値表（`YYYY-MM`）で分かる。
    """
    del year  # 呼び出し側の形をそろえるために受け取るだけ
    return f"{month}月"


def _sum_month(targets: Sequence[DividendReceipt], year: int, month: int) -> Decimal:
    return sum(
        (
            receipt.amount_jpy
            for receipt in targets
            if receipt.received_on.year == year and receipt.received_on.month == month
        ),
        start=Decimal("0"),
    )


def _sum_year(targets: Sequence[DividendReceipt], year: int) -> Decimal:
    return sum(
        (receipt.amount_jpy for receipt in targets if receipt.received_on.year == year),
        start=Decimal("0"),
    )


def _to_fraction(amount: Decimal) -> Fraction:
    return Fraction(str(amount))


def _yen_from_fraction(value: Fraction) -> str:
    return fmt.yen(Decimal(value.numerator) / Decimal(value.denominator))
