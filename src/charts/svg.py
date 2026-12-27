"""SVG 要素の組み立てとエスケープ（計画 `docs/plans/2026-09-24-3d1-price-chart.md` Task 2、
設計 `docs/specs/2026-09-24-3d-charts-design.md` 2-1〜2-2章）。

`Markup` を作るのはこのモジュールの `render_svg` だけ。テンプレートでは `|safe` を
使わず、`src/charts/` の外から呼ぶ公開関数も `render_svg` だけにする（二重エスケープを
避けるため。`render_svg` は受け取った `body` を再エスケープしない）。
"""

import re
from collections.abc import Mapping, Sequence
from typing import Literal
from xml.sax.saxutils import escape, quoteattr

from markupsafe import Markup

# クラス名の注入を塞ぐ（属性値から脱出できる文字を一切許さない）。
# ⚠ `fullmatch` で使う（`match` と `$` だと末尾の改行が通る）
_CLASS_PATTERN = re.compile(r"[a-z0-9_ -]+")
_ANCHORS = ("start", "middle", "end")


def coord(value: float) -> str:
    """座標・寸法を小数1桁の文字列にする（出力を決定的にするため）。

    `-0.04` のような値は `.1f` で `"-0.0"` になるので `"0.0"` に直す。
    """
    formatted = f"{value:.1f}"
    if formatted == "-0.0":
        return "0.0"
    return formatted


def text_escape(value: str) -> str:
    """SVG のテキストノードへ入れる文字列をエスケープする（`&` `<` `>` のみ）。"""
    return escape(value)


def _validate_cls(cls: str) -> None:
    """`cls` がクラス名として安全な文字だけで出来ていることを確かめる。"""
    if not _CLASS_PATTERN.fullmatch(cls):
        raise ValueError(f"cls が不正です（受け取った値: {cls!r}）")


def reading_parts(*, top: float, bottom: float) -> list[str]:
    """なぞった日の終値を出す物（縦の線・点・値・日付）。初めは隠し、`web/scene/chart.js` が動かす。"""
    return [
        f'<line class="chart__scan" x1="0" x2="0" y1="{coord(top)}" y2="{coord(bottom)}" hidden />',
        '<circle class="chart__spot" cx="0" cy="0" r="4.50" hidden />',
        f'<text class="chart__tip" x="0" y="{coord(top - 6)}" hidden></text>',
        f'<text class="chart__tip chart__tip--day" x="0" y="{coord(top - 21)}" hidden></text>',
    ]


def line(x1: float, y1: float, x2: float, y2: float, cls: str) -> str:
    """`<line>` 要素。座標は `coord` を通す。"""
    _validate_cls(cls)
    return (
        f'<line x1="{coord(x1)}" y1="{coord(y1)}" x2="{coord(x2)}" y2="{coord(y2)}" '
        f'class="{cls}" />'
    )


def _points_text(name: str, points: Sequence[tuple[float, float]], least: int) -> str:
    if len(points) < least:
        raise ValueError(f"{name} は{least}点以上が必要です（受け取った点数: {len(points)}）")
    return " ".join(f"{coord(x)},{coord(y)}" for x, y in points)


def polyline(points: Sequence[tuple[float, float]], cls: str) -> str:
    """`<polyline>` 要素。点が2未満なら `ValueError`。"""
    _validate_cls(cls)
    return f'<polyline points="{_points_text("polyline", points, 2)}" class="{cls}" />'


def polygon(points: Sequence[tuple[float, float]], cls: str) -> str:
    """`<polygon>` 要素。点が3未満なら `ValueError`。"""
    _validate_cls(cls)
    return f'<polygon points="{_points_text("polygon", points, 3)}" class="{cls}" />'


def circle(cx: float, cy: float, r: float, cls: str) -> str:
    """`<circle>` 要素。座標と半径は `coord` を通す。"""
    _validate_cls(cls)
    return f'<circle cx="{coord(cx)}" cy="{coord(cy)}" r="{coord(r)}" class="{cls}" />'


def rect(x: float, y: float, width: float, height: float, cls: str) -> str:
    """`<rect>` 要素。座標・寸法は `coord` を通す。"""
    _validate_cls(cls)
    return (
        f'<rect x="{coord(x)}" y="{coord(y)}" width="{coord(width)}" '
        f'height="{coord(height)}" class="{cls}" />'
    )


def text(
    x: float,
    y: float,
    content: str,
    cls: str,
    anchor: Literal["start", "middle", "end"] = "start",
) -> str:
    """`<text>` 要素。`content` はテキストノードなので `text_escape` を通す。"""
    _validate_cls(cls)
    if anchor not in _ANCHORS:
        raise ValueError(f"anchor が不正です（受け取った値: {anchor!r}）")
    return (
        f'<text x="{coord(x)}" y="{coord(y)}" class="{cls}" text-anchor="{anchor}">'
        f"{text_escape(content)}</text>"
    )


def render_svg(
    *,
    width: int,
    height: int,
    title: str,
    desc: str,
    body: Sequence[str],
    cls: str = "chart",
    data: Mapping[str, str] | None = None,
) -> Markup:
    """SVG 全体を組み立てる。`Markup` を返すのはこの関数だけ。

    `<title>`・`<desc>` と `data`（`data-*` の値。画面の JS が読む）はここでエスケープする。
    ⚠ `body` の各要素は上の要素関数が作った文字列である前提で、ここでは再エスケープしない
    （二重エスケープになるため）。
    """
    _validate_cls(cls)
    for name in data or {}:
        _validate_cls(name)
    attributes = "".join(
        f" data-{name}={quoteattr(value)}" for name, value in (data or {}).items()
    )
    head = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="100%" role="img" class="{cls}"{attributes}>'
        f"<title>{text_escape(title)}</title>"
        f"<desc>{text_escape(desc)}</desc>"
    )
    return Markup(head + "".join(body) + "</svg>")
