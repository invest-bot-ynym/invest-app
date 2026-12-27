"""売りの線の図の SVG（`docs/design/2026-12-25-p4-parts.md` の 3-8・3-9）。

座標と文は `src/view/sell_lines.py` が決め、ここは要素に組むだけ。値段の線は架空の動きで、実在の株価ではない。
殻は `path`・`defs`・グラデーションを消すので、`polyline`・`polygon`・`line`・`rect`・`circle`・`text` だけで描く。
"""

from dataclasses import dataclass

from markupsafe import Markup

from src.charts import svg

WIDTH = 346
HEIGHT = 236


@dataclass(frozen=True)
class Level:
    """横の線 1 本。`sell` は、下回ると合図になる線。"""

    y: float
    x1: float
    x2: float
    sell: bool = False


@dataclass(frozen=True)
class Label:
    """線の名前。`y` は字の上の端。`value` は 2 行目（無ければ空）。"""

    y: float
    name: str
    value: str = ""
    anchor_x: float = 238


@dataclass(frozen=True)
class Deadline:
    """期限の縦の線と、その名前。"""

    x: float
    text: str


@dataclass(frozen=True)
class SellLines:
    title: str
    desc: str
    path: tuple[tuple[float, float], ...]
    floor: float  # 値段の線の下の面と、合図の面の上の端
    under: float  # 合図の面の高さ（0 なら描かない）
    levels: tuple[Level, ...]
    labels: tuple[Label, ...]
    deadline: Deadline | None = None


def render(figure: SellLines) -> Markup:
    path = list(figure.path)
    end_x, end_y = path[-1]
    body = []
    if figure.under > 0:
        body.append(svg.rect(0, figure.floor, 228, figure.under, "lines__under"))
    body.append(svg.polygon([*path, (end_x, figure.floor), (path[0][0], figure.floor)], "lines__above"))
    for level in figure.levels:
        cls = "lines__line is-sell" if level.sell else "lines__line"
        body.append(svg.line(level.x1, level.y, level.x2, level.y, cls))
    if figure.deadline is not None:
        mark = figure.deadline
        body.append(svg.line(mark.x, 10, mark.x, 204, "lines__line"))
        body.append(svg.text(mark.x, 226, mark.text, "lines__name", "end"))
    body.append(svg.polyline(path, "lines__path"))
    body.append(svg.circle(end_x, end_y, 10, "lines__halo"))
    body.append(svg.circle(end_x, end_y, 5, "lines__dot"))
    for label in figure.labels:
        body.append(svg.text(label.anchor_x, label.y + 13, label.name, "lines__name"))
        if label.value:
            body.append(svg.text(label.anchor_x, label.y + 30, label.value, "lines__value"))
    return svg.render_svg(
        width=WIDTH, height=HEIGHT, title=figure.title, desc=figure.desc, body=body, cls="lines"
    )
