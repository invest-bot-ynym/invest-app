"""負の値を描ける棒グラフ（計画 `docs/plans/2026-09-24-3d3-financial-trends.md` Task 3、
設計 `docs/specs/2026-09-24-3d-charts-design.md` 4-5章）。

`bar_chart.py` と同じ `src/charts/svg.py`・`src/charts/scale.py` を使う純粋関数。
`bar_chart.py` は負の値を許さないため、業績推移（営業利益率の低下・FCFの赤字など）を
描くのにこちらを別に用意する。DB もテンプレートも触らない。
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from fractions import Fraction

from markupsafe import Markup

from src.charts import svg
from src.charts.scale import LinearScale, nice_ticks

_WIDTH = 358
_HEIGHT = 150
_X_LO = 8.0
_X_HI = 310.0
_Y_LO = 118.0
_Y_HI = 8.0
_AXIS_X = 314.0
_LABEL_Y = 132.0
_MISSING_Y = 146.0
_BAR_WIDTH_TOTAL = 302.0
_BAR_WIDTH_RATIO = Fraction(6, 10)
_LABEL_SKIP_THRESHOLD = 13
_PAD_RATIO = Fraction(5, 100)


@dataclass(frozen=True)
class SignedBarDatum:
    """棒1本分のデータ。`value` が `None` のときは棒を描かず、ラベルの下に「?」を出す。"""

    label: str
    value: Fraction | None


def render_signed_bar_chart(
    *,
    title: str,
    desc: str,
    data: Sequence[SignedBarDatum],
    value_text: Callable[[Fraction], str],
) -> Markup:
    """正負どちらも描ける棒グラフを描く。0の位置には必ず基準線を引く。

    `data` が空、または値のある点が0個なら `ValueError`（呼び出し側が「描かない」を決める）。
    """
    if not data:
        raise ValueError("data が空です")
    values = [datum.value for datum in data if datum.value is not None]
    if not values:
        raise ValueError("値のある点が0個です")

    domain_lo, domain_hi = _padded_domain(min(Fraction(0), *values), max(Fraction(0), *values))
    ticks = nice_ticks(domain_lo, domain_hi) if domain_lo != domain_hi else (Fraction(0),)
    y_scale = LinearScale(
        domain_lo=domain_lo,
        domain_hi=domain_hi if domain_hi != domain_lo else Fraction(1),
        range_lo=_Y_LO,
        range_hi=_Y_HI,
    )

    body: list[str] = []
    body.extend(_grid_and_axis(ticks, y_scale, value_text))
    body.append(svg.line(_X_LO, y_scale.map(Fraction(0)), _X_HI, y_scale.map(Fraction(0)), cls="chart__zero"))
    body.extend(_bars_and_labels(data, y_scale))

    rendered = svg.render_svg(
        width=_WIDTH, height=_HEIGHT, title=title, desc=desc, body=body
    )
    return rendered


def _padded_domain(lo: Fraction, hi: Fraction) -> tuple[Fraction, Fraction]:
    """値のある側だけに 5% の余白を足す（0 の側は 0 のまま。棒は 0 から伸びるため）。

    ⚠ 余白が無いと、最大（最小）の棒が描画域の端に接し、端の目盛りの線・文字と重なる
    （2026-09-24 の Codex Full Review の指摘）。`scale.padded` は両側に足すので、
    正だけのグラフで 0 の下に空きができる。ここでは片側ずつ足す。
    """
    pad = (hi - lo) * _PAD_RATIO
    return (lo - pad if lo < 0 else lo, hi + pad if hi > 0 else hi)


def _grid_and_axis(
    ticks: Sequence[Fraction], y_scale: LinearScale, value_text: Callable[[Fraction], str]
) -> list[str]:
    body: list[str] = []
    for tick in ticks:
        y = y_scale.map(tick)
        body.append(svg.line(_X_LO, y, _X_HI, y, cls="chart__grid"))
        body.append(svg.text(_AXIS_X, y, value_text(tick), cls="chart__axis-text"))
    return body


def _bars_and_labels(data: Sequence[SignedBarDatum], y_scale: LinearScale) -> list[str]:
    body: list[str] = []
    count = len(data)
    slot_width = _BAR_WIDTH_TOTAL / count
    bar_width = slot_width * float(_BAR_WIDTH_RATIO)
    show_all_labels = count < _LABEL_SKIP_THRESHOLD
    zero_y = y_scale.map(Fraction(0))
    for index, datum in enumerate(data):
        center_x = _X_LO + slot_width * (index + 0.5)
        if datum.value is None:
            body.append(
                svg.text(
                    center_x,
                    _MISSING_Y,
                    "?",
                    cls="chart__axis-text",
                    anchor="middle",
                )
            )
        elif datum.value > 0:
            top_y = y_scale.map(datum.value)
            body.append(
                svg.rect(
                    center_x - bar_width / 2,
                    top_y,
                    bar_width,
                    zero_y - top_y,
                    cls="chart__bar chart__bar--financial",
                )
            )
        elif datum.value < 0:
            bottom_y = y_scale.map(datum.value)
            body.append(
                svg.rect(
                    center_x - bar_width / 2,
                    zero_y,
                    bar_width,
                    bottom_y - zero_y,
                    cls="chart__bar chart__bar--negative",
                )
            )
        if show_all_labels or index % 2 == 0:
            body.append(
                svg.text(
                    center_x,
                    _LABEL_Y,
                    datum.label,
                    cls="chart__axis-text",
                    anchor="middle",
                )
            )
    return body
