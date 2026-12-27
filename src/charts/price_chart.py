"""価格チャートの点・集約・描画（計画 `docs/plans/2026-09-24-3d1-price-chart.md` Task 3）。

色は `chart.css` の役割で、ここでは SVG 要素へ `class` を付けるだけ（`Global Constraints`）。
SMA は `src/scoring/technical_indicators.py` の `simple_moving_average` をそのまま使う
（別実装を書くと評価日の値が `TechnicalInputs` とずれる）。
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from fractions import Fraction
from typing import Literal

from markupsafe import Markup

from src.charts.period import ChartPeriod
from src.charts.scale import LinearScale, padded
from src.charts.svg import (
    circle,
    line,
    polygon,
    polyline,
    reading_parts,
    render_svg,
    text,
)
from src.charts.types import PriceBarInput
from src.scoring.technical_indicators import simple_moving_average

# 図の形（docs/design/2026-12-25-p4-parts.md の 3-2）。線の名前と値は右端に直接書き、目盛りと凡例は置かない
_WIDTH = 346
_HEIGHT = 254
_X_END = 232.0  # 今日の終値の x
_LINE_END = 240.0
_NAME_X = 249.0
_TOP = 34.0
_BOTTOM = 222.0
_MONTH_Y = 246.0
_MARK_Y = 28.0
_NAME_GAP = 37.0  # 右端の名前どうしの、縦の最小の間隔
_MONTH_LABEL_THIN_THRESHOLD = 7
_KANJI_WIDTH, _DIGIT_WIDTH, _LABEL_GAP = 12.5, 8.0, 5.0  # 月の文字（12.5px）の 1 字の幅と、隣との空き

MAX_POINTS = 260

LineKind = Literal["buy", "stop", "trail", "drop", "high"]


@dataclass(frozen=True)
class PricePoint:
    """1点ぶんの終値・出来高・SMA（`price_points` の出力・数値表の行）。"""

    day: date
    close: Fraction
    volume: int | None
    sma50: Fraction | None
    sma200: Fraction | None


@dataclass(frozen=True)
class RefLine:
    """横の線。`kind` は塗り（chart.css の `chart__ref--*`）を選ぶ。stop・trail・drop が合図の線。"""

    name: str
    value: Fraction
    kind: LineKind

    @property
    def is_signal(self) -> bool:
        return self.kind in ("stop", "trail", "drop")


@dataclass(frozen=True)
class Marker:
    """買った日・決算日など、チャートへ縦線と文字で示す1点。"""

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


def _day_text(day: date, last: date) -> str:
    """「12月1日」。図の最後の日と違う年なら年を付ける。"""
    year = "" if day.year == last.year else f"{day.year}年"
    return f"{year}{day.month}月{day.day}日"


def render_price_chart(
    *,
    ticker: str,
    bars: Sequence[PriceBarInput],
    period: ChartPeriod,
    lines: Sequence[RefLine],
    markers: Sequence[Marker],
) -> PriceChart:
    """終値の図。横の線（買値・合図の線・高値）と今日の終値は、右端に名前と値を付ける。

    50 日線・200 日線・出来高は図に描かず、数値の表（`rows`）に残す。
    """
    displayed = limit_points(price_points(bars)[-period.days :])
    if len(displayed) < 2:
        return PriceChart(
            svg=None,
            rows=tuple(reversed(displayed)),
            note="価格データが2日分未満のため描けません",
        )
    note = f"取得済みは{len(displayed)}日分です" if len(displayed) < period.days else None

    closes = [point.close for point in displayed]
    values = [*closes, *(ref.value for ref in lines)]
    scale = LinearScale(*padded(min(values), max(values)), _BOTTOM, _TOP)
    step = _X_END / (len(displayed) - 1)
    curve = [(index * step, scale.map(close)) for index, close in enumerate(closes)]
    signal = max((ref.value for ref in lines if ref.is_signal), default=None)
    broke = [] if signal is None else _under(curve, scale.map(signal))

    body: list[str] = []
    body += _months(displayed, step)
    body.append(polygon([(0.0, _BOTTOM), *curve, (_X_END, _BOTTOM)], "chart__area"))
    for ref in lines:
        y = scale.map(ref.value)
        body.append(line(0, y, _LINE_END, y, f"chart__ref chart__ref--{ref.kind}"))
    body += _marks(displayed, step, markers)
    body.append(polyline(curve, "chart__glow"))
    body.append(polyline(curve, "chart__close"))
    if len(broke) > 1:
        body.append(polyline(broke, "chart__broke"))
    end_x, end_y = curve[-1]
    under = " is-under" if broke else ""
    body.append(circle(end_x, end_y, 9, f"chart__halo{under}"))
    body.append(circle(end_x, end_y, 4, f"chart__dot{under}"))
    body += _names([("終値", closes[-1], end_y, "now"), *((r.name, r.value, scale.map(r.value), r.kind) for r in lines)])
    body += reading_parts(top=_TOP, bottom=_BOTTOM)

    first, last = displayed[0].day, displayed[-1].day
    named = "・".join(["終値", *(ref.name for ref in lines)])
    svg = render_svg(
        width=_WIDTH,
        height=_HEIGHT,
        title=f"{ticker} の株価（{period.label}）",
        desc=f"{_day_text(first, last)}から{_day_text(last, last)}までの{named}。数値は下の表にある",
        body=body,
        data={
            "dates": ",".join(_day_text(p.day, last) for p in displayed),
            "closes": ",".join(f"{float(close):.2f}" for close in closes),
        },
    )
    return PriceChart(svg=svg, rows=tuple(reversed(displayed)), note=note)


def _under(curve: Sequence[tuple[float, float]], line_y: float) -> list[tuple[float, float]]:
    """今、合図の線以下にいるときの、線を割ってから今日までの折れ線。線より上なら空。"""
    start = len(curve)
    while start and curve[start - 1][1] >= line_y:  # y は下ほど大きい
        start -= 1
    found = list(curve[start:])
    if not found or start == 0:
        return found
    (x0, y0), (x1, y1) = curve[start - 1], curve[start]
    crossed = x0 + (x1 - x0) * (line_y - y0) / (y1 - y0)
    return [(crossed, line_y), *found]


def _months(displayed: Sequence[PricePoint], step: float) -> list[str]:
    """月の変わり目の縦の線と、下の月の文字。"""
    turns = [
        index
        for index in range(1, len(displayed))
        if displayed[index].day.month != displayed[index - 1].day.month
    ]
    if len(turns) >= _MONTH_LABEL_THIN_THRESHOLD:
        turns = turns[::2]
    parts: list[str] = []
    free = 0.0  # 前の文字の右の端。重なる月は、線だけを引く
    for index in turns:
        x = index * step
        label = _month_label(displayed[index])
        parts.append(line(x, _TOP, x, _BOTTOM, "chart__month"))
        if x < free:
            continue
        parts.append(text(x, _MONTH_Y, label, "chart__name"))
        free = x + sum(_DIGIT_WIDTH if char.isdigit() else _KANJI_WIDTH for char in label) + _LABEL_GAP
    return parts


def _marks(displayed: Sequence[PricePoint], step: float, markers: Sequence[Marker]) -> list[str]:
    parts: list[str] = []
    for marker in markers:
        if not displayed[0].day <= marker.day <= displayed[-1].day:
            continue
        x = _marker_index(displayed, marker.day) * step
        parts.append(line(x, _TOP, x, _BOTTOM, "chart__marker"))
        label_x = min(_X_END - 20, max(20.0, x))
        parts.append(text(label_x, _MARK_Y, marker.label, "chart__name chart__mark", anchor="middle"))
    return parts


def _names(items: Sequence[tuple[str, Fraction, float, str]]) -> list[str]:
    """右端の名前と値。線の高さに置き、近いものは間隔を空けて上下にずらし、線と結ぶ。"""
    placed = sorted(items, key=lambda item: item[2])
    ys = [min(max(y, _TOP - 18), _BOTTOM - 6) for _, _, y, _ in placed]
    for index in range(1, len(ys)):
        ys[index] = max(ys[index], ys[index - 1] + _NAME_GAP)
    limit = _BOTTOM + 8
    for index in range(len(ys) - 1, -1, -1):  # 下へはみ出した分を、下から詰め直す
        ys[index] = min(ys[index], limit)
        limit = ys[index] - _NAME_GAP
    parts: list[str] = []
    for (name, value, y, kind), at in zip(placed, ys, strict=True):
        parts.append(polyline([(_LINE_END, y), (_NAME_X - 4, at)], f"chart__lead chart__lead--{kind}"))
        parts.append(text(_NAME_X, at - 1, name, f"chart__name chart__name--{kind}"))
        parts.append(text(_NAME_X, at + 14, f"${float(value):,.2f}", f"chart__value chart__value--{kind}"))
    return parts


def _marker_index(displayed: Sequence[PricePoint], day: date) -> int:
    """`day` と同じ日の点、無ければ直後の点の index を返す（呼び出し前に範囲内であること）。"""
    for i, point in enumerate(displayed):
        if point.day >= day:
            return i
    return len(displayed) - 1


def _month_label(point: PricePoint) -> str:
    """月の文字。1月だけ年を添える。"""
    if point.day.month == 1:
        return f"{point.day.year}年1月"
    return f"{point.day.month}月"
