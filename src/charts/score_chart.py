"""ROTATION スコア推移のチャート（計画 `docs/plans/2026-09-24-3d1-price-chart.md` Task 3、
設計 `docs/specs/2026-09-24-3d-charts-design.md` 3-2章）。

`price_chart.py` と同じ `src/charts/svg.py`・`src/charts/scale.py` を使う純粋関数。
DB もテンプレートも触らない。
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from fractions import Fraction

from markupsafe import Markup

from src.charts import svg
from src.charts.scale import LinearScale

_WIDTH = 358
_HEIGHT = 140
_X_LO = 8.0
_X_HI = 310.0
_Y_LO = 112.0
_Y_HI = 8.0
_AXIS_X = 314.0
_LABEL_Y = 128.0
_TICKS = (Fraction(0), Fraction(50), Fraction(100))

_TITLE = "ROTATION スコアの推移"
_NOTE_TOO_FEW = "推移は2回分たまってから表示します"


@dataclass(frozen=True)
class ScorePoint:
    """ある日の ROTATION スコア。判定できなかった日は `score=None`。"""

    day: date
    score: int | None


@dataclass(frozen=True)
class ScoreChart:
    """スコア推移チャートの結果。`rows` は表の表示用に新しい順。"""

    svg: Markup | None
    rows: tuple[ScorePoint, ...]
    note: str | None


def render_score_chart(points: Sequence[ScorePoint]) -> ScoreChart:
    """スコア推移を描く。`points` は古い順で渡される前提。

    score が None でない点が2未満なら描かず、`note` だけを返す（`rows` は出す）。
    """
    rows = tuple(reversed(points))
    valid = [point for point in points if point.score is not None]
    if len(valid) < 2:
        return ScoreChart(svg=None, rows=rows, note=_NOTE_TOO_FEW)

    x_scale = LinearScale(
        domain_lo=Fraction(points[0].day.toordinal()),
        domain_hi=Fraction(points[-1].day.toordinal()),
        range_lo=_X_LO,
        range_hi=_X_HI,
    )
    y_scale = LinearScale(
        domain_lo=Fraction(0),
        domain_hi=Fraction(100),
        range_lo=_Y_LO,
        range_hi=_Y_HI,
    )

    body: list[str] = []
    body.extend(_grid_and_axis(y_scale))
    body.extend(_line_segments(points, x_scale, y_scale))
    body.extend(_dots(valid, x_scale, y_scale))
    body.extend(_edge_labels(valid, x_scale))

    first_day = points[0].day
    last_day = points[-1].day
    desc = (
        f"{first_day.isoformat()} から {last_day.isoformat()} までの "
        "ROTATION スコア（0〜100）。数値は下の表にある"
    )
    rendered = svg.render_svg(
        width=_WIDTH, height=_HEIGHT, title=_TITLE, desc=desc, body=body
    )
    return ScoreChart(svg=rendered, rows=rows, note=None)


def _grid_and_axis(y_scale: LinearScale) -> list[str]:
    body: list[str] = []
    for tick in _TICKS:
        y = y_scale.map(tick)
        body.append(svg.line(_X_LO, y, _X_HI, y, cls="chart__grid"))
        body.append(svg.text(_AXIS_X, y, str(int(tick)), cls="chart__axis-text"))
    return body


def _line_segments(
    points: Sequence[ScorePoint], x_scale: LinearScale, y_scale: LinearScale
) -> list[str]:
    body: list[str] = []
    segment: list[tuple[float, float]] = []
    for point in points:
        if point.score is None:
            if len(segment) >= 2:
                body.append(svg.polyline(segment, cls="chart__line chart__line--score"))
            segment = []
            continue
        x = x_scale.map(Fraction(point.day.toordinal()))
        y = y_scale.map(Fraction(point.score))
        segment.append((x, y))
    if len(segment) >= 2:
        body.append(svg.polyline(segment, cls="chart__line chart__line--score"))
    return body


def _dots(
    valid: Sequence[ScorePoint], x_scale: LinearScale, y_scale: LinearScale
) -> list[str]:
    body: list[str] = []
    for point in valid:
        assert point.score is not None
        x = x_scale.map(Fraction(point.day.toordinal()))
        y = y_scale.map(Fraction(point.score))
        body.append(svg.circle(x, y, 2.5, cls="chart__dot chart__dot--score"))
    return body


def _edge_labels(valid: Sequence[ScorePoint], x_scale: LinearScale) -> list[str]:
    first = valid[0]
    last = valid[-1]
    first_x = x_scale.map(Fraction(first.day.toordinal()))
    last_x = x_scale.map(Fraction(last.day.toordinal()))
    return [
        svg.text(
            first_x,
            _LABEL_Y,
            f"{first.day.month}/{first.day.day}",
            cls="chart__axis-text",
            anchor="start",
        ),
        svg.text(
            last_x,
            _LABEL_Y,
            f"{last.day.month}/{last.day.day}",
            cls="chart__axis-text",
            anchor="end",
        ),
    ]
