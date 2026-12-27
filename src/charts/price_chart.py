"""価格チャートの点・集約・描画（計画 `docs/plans/2026-09-24-3d1-price-chart.md` Task 3）。

色は `chart.css` の役割で、ここでは SVG 要素へ `class` を付けるだけ（`Global Constraints`）。
SMA は `src/scoring/technical_indicators.py` の `simple_moving_average` をそのまま使う
（別実装を書くと評価日の値が `TechnicalInputs` とずれる）。
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from fractions import Fraction

from markupsafe import Markup

from src.charts.period import ChartPeriod
from src.charts.scale import LinearScale, nice_ticks, padded
from src.charts.svg import line, polyline, rect, render_svg, text
from src.charts.types import PriceBarInput
from src.scoring.technical_indicators import simple_moving_average

# viewBox とレイアウト（計画 Task 3-4）。
_VIEW_WIDTH = 358
_VIEW_HEIGHT = 250
_X_LEFT = 8.0
_X_RIGHT = 310.0
_PRICE_Y_TOP = 8.0
_PRICE_Y_BOTTOM = 168.0
_VOLUME_Y_TOP = 184.0
_VOLUME_Y_BOTTOM = 224.0
_AXIS_TEXT_X = 314.0
_LABEL_X = 10.0
_VOLUME_LABEL_Y = 194.0
_MONTH_Y = 242.0
_MARKER_TEXT_Y = 6.0
_MARKER_TEXT_X_MIN = 20.0
_MARKER_TEXT_X_MAX = 300.0
_MONTH_LABEL_THIN_THRESHOLD = 7

MAX_POINTS = 260


@dataclass(frozen=True)
class PricePoint:
    """1点ぶんの終値・出来高・SMA（`price_points` の出力・数値表の行）。"""

    day: date
    close: Fraction
    volume: int | None
    sma50: Fraction | None
    sma200: Fraction | None


@dataclass(frozen=True)
class Marker:
    """起点日・決算日など、チャートへ縦線と文字で示す1点。"""

    day: date
    label: str


@dataclass(frozen=True)
class PriceChart:
    """`render_price_chart` の出力。`rows` は描いた点を新しい順に並べたもの（数値表用）。"""

    svg: Markup | None
    rows: tuple[PricePoint, ...]
    note: str | None


def price_points(bars: Sequence[PriceBarInput]) -> list[PricePoint]:
    """`bars`（日付順）の各日について、その日までの終値で SMA50/200 を求める。

    ⚠ 日ごとに `simple_moving_average` を呼び直すと、300本で1回の表示に約370ms
    かかった（2026-09-24 実測。`Fraction` の加算が日数×期間回になる）。そこで
    累積和の差で求める。`Fraction` は誤差の無い計算なので、値は
    `simple_moving_average(その日までの終値, 期間)` と完全に一致する
    （`tests/test_charts_price.py` が全点で照合する）。
    最後の点だけは `simple_moving_average` そのもので求め、評価日の値が
    `TechnicalInputs` と同じ関数から出ることを保つ。
    """
    closes = [bar.close for bar in bars]
    prefix = [Fraction(0)]
    for close in closes:
        prefix.append(prefix[-1] + close)

    def rolling(index: int, period: int) -> Fraction | None:
        end = index + 1
        if end < period:
            return None
        return (prefix[end] - prefix[end - period]) / period

    points = [
        PricePoint(
            day=bar.day,
            close=bar.close,
            volume=bar.volume,
            sma50=rolling(index, 50),
            sma200=rolling(index, 200),
        )
        for index, bar in enumerate(bars)
    ]
    if points:
        last = points[-1]
        points[-1] = PricePoint(
            day=last.day,
            close=last.close,
            volume=last.volume,
            sma50=simple_moving_average(closes, 50),
            sma200=simple_moving_average(closes, 200),
        )
    return points


def limit_points(points: Sequence[PricePoint]) -> list[PricePoint]:
    """`MAX_POINTS` 以下ならそのまま。超えたら ISO 週ごとに集約する。

    週の代表点: 日付・終値・SMA は週の最後の点、出来高は週の合計（全部 None なら None）。
    """
    if len(points) <= MAX_POINTS:
        return list(points)

    weeks: list[list[PricePoint]] = []
    for point in points:
        week_key = point.day.isocalendar()[:2]
        if weeks and weeks[-1][-1].day.isocalendar()[:2] == week_key:
            weeks[-1].append(point)
        else:
            weeks.append([point])

    aggregated: list[PricePoint] = []
    for week in weeks:
        last = week[-1]
        volumes = [v for p in week if (v := p.volume) is not None]
        aggregated.append(
            PricePoint(
                day=last.day,
                close=last.close,
                volume=sum(volumes) if volumes else None,
                sma50=last.sma50,
                sma200=last.sma200,
            )
        )
    return aggregated


def render_price_chart(
    *,
    ticker: str,
    bars: Sequence[PriceBarInput],
    period: ChartPeriod,
    lines: Sequence[tuple[str, Fraction]],
    markers: Sequence[Marker],
) -> PriceChart:
    """価格チャートを組み立てる（計画 Task 3 の手順1〜11）。`lines` は横の参照線（見出しと値）。"""
    points = price_points(bars)
    displayed = limit_points(points[-period.days :])

    if len(displayed) < 2:
        return PriceChart(
            svg=None,
            rows=tuple(reversed(displayed)),
            note="価格データが2日分未満のため描けません",
        )

    note = f"取得済みは{len(displayed)}日分です" if len(displayed) < period.days else None

    count = len(displayed)
    xs = [_x_for_index(i, count) for i in range(count)]

    lo, hi = _price_domain(displayed, lines)
    ticks = nice_ticks(lo, hi)
    step = ticks[1] - ticks[0] if len(ticks) > 1 else Fraction(1)
    price_scale = LinearScale(lo, hi, _PRICE_Y_BOTTOM, _PRICE_Y_TOP)

    body: list[str] = []

    for tick in ticks:
        y = price_scale.map(tick)
        body.append(line(_X_LEFT, y, _X_RIGHT, y, "chart__grid"))
        body.append(text(_AXIS_TEXT_X, y, _format_price_tick(tick, step), "chart__axis-text"))

    close_xy = [(x, price_scale.map(p.close)) for x, p in zip(xs, displayed, strict=True)]
    body.append(polyline(close_xy, "chart__line chart__line--close"))

    for values, cls in (
        ([p.sma50 for p in displayed], "chart__line chart__line--sma50"),
        ([p.sma200 for p in displayed], "chart__line chart__line--sma200"),
    ):
        xy: list[tuple[float, float] | None] = [
            (x, price_scale.map(value)) if value is not None else None
            for x, value in zip(xs, values, strict=True)
        ]
        for segment in _segments(xy):
            if len(segment) >= 2:
                body.append(polyline(segment, cls))

    for label, value in lines:
        y = price_scale.map(value)
        body.append(line(_X_LEFT, y, _X_RIGHT, y, "chart__ref chart__ref--line"))
        body.append(text(_LABEL_X, y - 3, label, "chart__axis-text"))

    first_day = displayed[0].day
    last_day = displayed[-1].day
    for marker in markers:
        if not (first_day <= marker.day <= last_day):
            continue
        index = _marker_index(displayed, marker.day)
        x = xs[index]
        body.append(line(x, _PRICE_Y_TOP, x, _PRICE_Y_BOTTOM, "chart__marker"))
        label_x = min(_MARKER_TEXT_X_MAX, max(_MARKER_TEXT_X_MIN, x))
        body.append(text(label_x, _MARKER_TEXT_Y, marker.label, "chart__axis-text", anchor="middle"))

    volumes = [v for p in displayed if (v := p.volume) is not None]
    max_volume = max(volumes, default=0)
    volume_scale = LinearScale(Fraction(0), Fraction(max_volume), _VOLUME_Y_BOTTOM, _VOLUME_Y_TOP)
    bar_width = max(1.0, (_X_RIGHT - _X_LEFT) / count * 0.7)
    for x, point in zip(xs, displayed, strict=True):
        if point.volume is None:
            continue
        top = volume_scale.map(Fraction(point.volume))
        body.append(
            rect(
                x - bar_width / 2,
                top,
                bar_width,
                _VOLUME_Y_BOTTOM - top,
                "chart__bar chart__bar--volume",
            )
        )
    body.append(text(_LABEL_X, _VOLUME_LABEL_Y, "出来高", "chart__axis-text"))

    month_indices = [
        i for i in range(1, count) if displayed[i].day.month != displayed[i - 1].day.month
    ]
    if len(month_indices) >= _MONTH_LABEL_THIN_THRESHOLD:
        month_indices = month_indices[::2]
    for i in month_indices:
        body.append(text(xs[i], _MONTH_Y, _month_label(displayed[i]), "chart__axis-text"))

    svg = render_svg(
        width=_VIEW_WIDTH,
        height=_VIEW_HEIGHT,
        title=f"{ticker} の株価（{period.label}）",
        desc=(
            f"{first_day.isoformat()} から {last_day.isoformat()} までの"
            "終値・50日線・200日線・出来高。数値は下の表にある"
        ),
        body=body,
    )
    return PriceChart(svg=svg, rows=tuple(reversed(displayed)), note=note)


def _x_for_index(index: int, count: int) -> float:
    """点の並び順（等間隔）から x 座標を求める。"""
    if count <= 1:
        return (_X_LEFT + _X_RIGHT) / 2
    return _X_LEFT + index / (count - 1) * (_X_RIGHT - _X_LEFT)


def _price_domain(
    displayed: Sequence[PricePoint], lines: Sequence[tuple[str, Fraction]]
) -> tuple[Fraction, Fraction]:
    """縦軸（価格）の domain。終値・SMA（None を除く）・参照線の値の最小〜最大に余白を足す。"""
    values: list[Fraction] = [p.close for p in displayed]
    values.extend(v for p in displayed if (v := p.sma50) is not None)
    values.extend(v for p in displayed if (v := p.sma200) is not None)
    values.extend(value for _, value in lines)
    return padded(min(values), max(values))


def _format_price_tick(value: Fraction, step: Fraction) -> str:
    """目盛りの文字。刻みが1以上なら整数の桁区切り、未満なら小数2桁。"""
    if step >= 1:
        return f"${round(float(value)):,}"
    return f"${float(value):,.2f}"


def _segments(
    points: Sequence[tuple[float, float] | None],
) -> list[list[tuple[float, float]]]:
    """`None` で途切れる点列を、連続区間ごとのリストに分ける。"""
    segments: list[list[tuple[float, float]]] = []
    current: list[tuple[float, float]] = []
    for point in points:
        if point is None:
            if current:
                segments.append(current)
                current = []
            continue
        current.append(point)
    if current:
        segments.append(current)
    return segments


def _marker_index(displayed: Sequence[PricePoint], day: date) -> int:
    """`day` と同じ日の点、無ければ直後の点の index を返す（呼び出し前に範囲内であること）。"""
    for i, point in enumerate(displayed):
        if point.day >= day:
            return i
    return len(displayed) - 1


def _month_label(point: PricePoint) -> str:
    """月の文字。1月だけ年を添える。"""
    if point.day.month == 1:
        return f"{point.day.year}/1"
    return f"{point.day.month}月"
