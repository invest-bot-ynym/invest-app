"""配当の棒グラフ（計画 `docs/plans/2026-09-24-3d2-core-dividend.md` Task 2、
設計 `docs/specs/2026-09-24-3d-charts-design.md` 4-5章）。

`score_chart.py` と同じ `src/charts/svg.py`・`src/charts/scale.py` を使う純粋関数。
DB もテンプレートも触らない。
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
_BAR_WIDTH_TOTAL = 302.0
_BAR_WIDTH_RATIO = Fraction(6, 10)
_LABEL_SKIP_THRESHOLD = 13


@dataclass(frozen=True)
class BarDatum:
    """棒1本分のデータ。`value` は円未満まで扱える `Fraction`（負は不可）。"""

    label: str
    value: Fraction


def render_bar_chart(
    *,
    title: str,
    desc: str,
    data: Sequence[BarDatum],
    value_text: Callable[[Fraction], str],
) -> Markup:
    """棒グラフを描く。`data` が空なら `ValueError`（呼び出し側が「描かない」を決める）。

    値が負の `BarDatum` も `ValueError`（受取額は負にならない前提のため）。
    """
    if not data:
        raise ValueError("data が空です")
    for datum in data:
        if datum.value < 0:
            raise ValueError(f"value は0以上である必要があります（受け取った値: {datum.value!r}）")

    max_value = max((datum.value for datum in data), default=Fraction(0))
    ticks = nice_ticks(Fraction(0), max_value) if max_value > 0 else (Fraction(0),)
    y_scale = LinearScale(
        domain_lo=Fraction(0),
        domain_hi=max_value if max_value > 0 else Fraction(1),
        range_lo=_Y_LO,
        range_hi=_Y_HI,
    )

    body: list[str] = []
    body.extend(_grid_and_axis(ticks, y_scale, value_text))
    body.extend(_bars_and_labels(data, y_scale))

    rendered = svg.render_svg(
        width=_WIDTH, height=_HEIGHT, title=title, desc=desc, body=body
    )
    return rendered


def _grid_and_axis(
    ticks: Sequence[Fraction], y_scale: LinearScale, value_text: Callable[[Fraction], str]
) -> list[str]:
    body: list[str] = []
    for tick in ticks:
        y = y_scale.map(tick)
        body.append(svg.line(_X_LO, y, _X_HI, y, cls="chart__grid"))
        body.append(svg.text(_AXIS_X, y, value_text(tick), cls="chart__axis-text"))
    return body


def _bars_and_labels(data: Sequence[BarDatum], y_scale: LinearScale) -> list[str]:
    body: list[str] = []
    count = len(data)
    slot_width = _BAR_WIDTH_TOTAL / count
    bar_width = slot_width * float(_BAR_WIDTH_RATIO)
    show_all_labels = count < _LABEL_SKIP_THRESHOLD
    for index, datum in enumerate(data):
        center_x = _X_LO + slot_width * (index + 0.5)
        if datum.value > 0:
            top_y = y_scale.map(datum.value)
            height = _Y_LO - top_y
            body.append(
                svg.rect(
                    center_x - bar_width / 2,
                    top_y,
                    bar_width,
                    height,
                    cls="chart__bar chart__bar--dividend",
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
