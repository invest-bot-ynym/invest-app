"""売りの線の図の値（設定の画面と、合図の説明。`docs/design/2026-12-25-p4-parts.md` の 3-8・3-9）。

設定の画面の図は、買値を 100・高値を 118 とした値段から、設定の % で線の高さを決める。
合図の説明の図は、その合図に関係する線だけを、合図に当たる値動きと一緒に描く（高さは固定で、% は文字で出す）。
値段の動きは架空で、形は固定。
"""

from collections.abc import Callable, Sequence

from markupsafe import Markup

from src.analysis.signals import SignalKind
from src.charts.sell_lines import Deadline, Label, Level, SellLines, render
from src.domain.labels import SIGNAL_KIND_LABEL
from src.domain.types import Settings
from src.view import format as fmt

_BUY = 100.0
_HIGH = 118.0
_TOP = 26.0  # 高値の線の高さ
_SPAN = 144.0  # 高値からいちばん下の線までの長さ
_LOW_FLOOR = 90.0  # 線が高値のすぐ下に集まるときも、これより狭い幅には広げない
_LABEL_TOP = 2.0
_LABEL_BOTTOM = 208.0
_GAP = 3.0
_UNDER = 56.0  # 合図の面の高さ
_RIGHT = 228.0  # 線の右の端
_HIGH_X = 126.0  # 高値を付けた所
# 架空の値段の動き（x, 値段）。終わりの点は、各図で線の高さに置く
_BEFORE_HIGH = (
    (0, 100), (14, 101.5), (27, 99.2), (40, 103), (52, 105), (65, 104), (78, 109), (89, 111),
    (102, 113.5), (113, 112.5), (126, _HIGH), (137, 115), (149, 116), (162, 111.5), (175, 112.5),
)  # fmt: skip
_END_X = 188.0
# 買った後に伸びず、損切り線まで下げる動き（x, 買値から線までを 1 とした下げ幅）
_TO_STOP = (
    (0, 0.0), (14, -0.3), (27, 0.05), (40, -0.5), (52, -0.72), (65, -0.35), (78, -0.55), (89, -0.1),
    (102, -0.25), (113, 0.2), (126, 0.02), (137, 0.4), (149, 0.25), (162, 0.66), (175, 0.55), (_END_X, 1.0),
)  # fmt: skip
# 買値の近くを行き来したまま、期限の日に着く動き（x, 高さの差）
_TO_DEADLINE = (
    (0, 0.0), (16, -9.0), (31, 4.0), (46, -14.0), (62, -20.0), (77, -7.0), (93, -12.0), (108, 6.0),
    (124, 12.0), (139, 1.0), (155, -10.0), (170, -4.0), (186, -15.0), (201, -2.0), (215, -7.0), (_RIGHT, -4.0),
)  # fmt: skip
_NAME_HIGH = "高値"
_NAME_BUY = "買値"
_NAME_DRAWDOWN = "急落線"


def _scale(low: float) -> float:
    return _SPAN / (_HIGH - min(low, _LOW_FLOOR))


def _place(items: Sequence[tuple[float, str, str]]) -> tuple[Label, ...]:
    """(線の高さ, 名前, 値) を、重ならない高さに置く。2 行の名前は 34、1 行は 18 の高さ。"""
    ordered = sorted(items, key=lambda item: item[0])
    heights = [34.0 if value else 18.0 for _, _, value in ordered]
    tops = [max(_LABEL_TOP, y - 9) for y, _, _ in ordered]
    for index in range(1, len(tops)):
        tops[index] = max(tops[index], tops[index - 1] + heights[index - 1] + _GAP)
    limit = _LABEL_BOTTOM
    for index in range(len(tops) - 1, -1, -1):
        tops[index] = min(tops[index], limit - heights[index])
        limit = tops[index] - _GAP
    return tuple(Label(top, name, value) for top, (_, name, value) in zip(tops, ordered, strict=True))


def _path(y: Callable[[float], float], end: float) -> tuple[tuple[float, float], ...]:
    return (*((float(x), y(price)) for x, price in _BEFORE_HIGH), (_END_X, y(end)))


def _spoken(labels: Sequence[tuple[float, str, str]]) -> str:
    return "、".join(f"{name}（{value}）" if value else name for _, name, value in labels) + "の図"


def _below_buy(settings: Settings) -> str:
    return f"買値比 {fmt.MINUS}{settings.rotation_stop_pct}%"


def _below_high(pct: int) -> str:
    return f"高値比 {fmt.MINUS}{pct}%"


def _deadline(settings: Settings) -> Deadline:
    return Deadline(_RIGHT, f"期限 {settings.rotation_timeout_days} 取引日")


def rotation_lines(settings: Settings) -> Markup:
    """rotation の線の全部（設定の画面）。"""
    stop = _BUY * (1 - settings.rotation_stop_pct / 100)
    trail = _HIGH * (1 - settings.rotation_trail_pct / 100)
    k = _scale(min(stop, trail))

    def y(price: float) -> float:
        return _TOP + (_HIGH - price) * k

    names = [
        (y(_HIGH), _NAME_HIGH, ""),
        (y(trail), SIGNAL_KIND_LABEL[SignalKind.TRAIL], _below_high(settings.rotation_trail_pct)),
        (y(_BUY), _NAME_BUY, ""),
        (y(stop), SIGNAL_KIND_LABEL[SignalKind.STOP], _below_buy(settings)),
    ]
    deadline = _deadline(settings)
    floor = y(stop)
    return render(
        SellLines(
            title="売りの線の図",
            desc=f"{_spoken(names)}、{deadline.text}",
            path=_path(y, trail),
            floor=floor,
            under=min(_UNDER, _LABEL_BOTTOM - floor),
            levels=(
                Level(y(_HIGH), _HIGH_X, _RIGHT),
                Level(y(trail), _HIGH_X, _RIGHT, sell=True),
                Level(y(_BUY), 0, _RIGHT),
                Level(floor, 0, _RIGHT, sell=True),
            ),
            labels=_place(names),
            deadline=deadline,
        )
    )


def _stop_guide(settings: Settings) -> Markup:
    buy, stop = 92.0, 150.0
    names = [(buy, _NAME_BUY, ""), (stop, SIGNAL_KIND_LABEL[SignalKind.STOP], _below_buy(settings))]
    return render(
        SellLines(
            title="損切り線の図",
            desc=_spoken(names),
            path=tuple((float(x), buy + (stop - buy) * down) for x, down in _TO_STOP),
            floor=stop,
            under=_UNDER,
            levels=(Level(buy, 0, _RIGHT), Level(stop, 0, _RIGHT, sell=True)),
            labels=_place(names),
        )
    )


def _trail_guide(settings: Settings) -> Markup:
    trail = _HIGH * (1 - settings.rotation_trail_pct / 100)
    k = _scale(trail)

    def y(price: float) -> float:
        return _TOP + (_HIGH - price) * k

    names = [
        (y(_HIGH), _NAME_HIGH, ""),
        (y(trail), SIGNAL_KIND_LABEL[SignalKind.TRAIL], _below_high(settings.rotation_trail_pct)),
        (y(_BUY), _NAME_BUY, ""),
    ]
    return render(
        SellLines(
            title="利益保護線の図",
            desc=_spoken(names),
            path=_path(y, trail),
            floor=_TOP + _SPAN,
            under=0,
            levels=(
                Level(y(_HIGH), _HIGH_X, _RIGHT),
                Level(y(trail), _HIGH_X, _RIGHT, sell=True),
                Level(y(_BUY), 0, _RIGHT),
            ),
            labels=_place(names),
        )
    )


def _timeout_guide(settings: Settings) -> Markup:
    buy = 104.0
    names = [(buy, _NAME_BUY, "")]
    deadline = _deadline(settings)
    return render(
        SellLines(
            title="時間切れの図",
            desc=f"{_spoken(names)}、{deadline.text}",
            path=tuple((float(x), buy + shift) for x, shift in _TO_DEADLINE),
            floor=_TOP + _SPAN,
            under=0,
            levels=(Level(buy, 0, _RIGHT),),
            labels=_place(names),
            deadline=deadline,
        )
    )


def _drawdown_guide(settings: Settings) -> Markup:
    line = _HIGH * (1 - settings.multibagger_drawdown_pct / 100)
    k = _scale(line)

    def y(price: float) -> float:
        return _TOP + (_HIGH - price) * k

    floor = y(line)
    names = [
        (y(_HIGH), _NAME_HIGH, ""),
        (floor, _NAME_DRAWDOWN, _below_high(settings.multibagger_drawdown_pct)),
    ]
    return render(
        SellLines(
            title="急落線の図",
            desc=_spoken(names),
            path=_path(y, line),
            floor=floor,
            under=min(_UNDER, _LABEL_BOTTOM - floor),
            levels=(Level(y(_HIGH), _HIGH_X, _RIGHT), Level(floor, 0, _RIGHT, sell=True)),
            labels=_place(names),
        )
    )


# 線か期限で決まる合図だけに図がある
_GUIDES: dict[SignalKind, Callable[[Settings], Markup]] = {
    SignalKind.STOP: _stop_guide,
    SignalKind.TRAIL: _trail_guide,
    SignalKind.TIMEOUT: _timeout_guide,
    SignalKind.DRAWDOWN: _drawdown_guide,
}


def guide_lines(kind: SignalKind, settings: Settings) -> Markup | None:
    """合図の説明の図。線の無い合図は None。"""
    draw = _GUIDES.get(kind)
    return None if draw is None else draw(settings)
