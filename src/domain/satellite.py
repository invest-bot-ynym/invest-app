"""サテライト上限の使用率。HOME_SCREEN.md 6章。

上限はサテライト1銘柄あたりに掛かる。コア銘柄には掛からない。
判定は取得金額のみで行い、時価が上限を超えても超過扱いにしない。
取得金額は USD のまま扱う（上限が USD 建てなので、為替で判断がぶれないようにする）。
"""

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

_HUNDRED = Decimal("100")
_APPROACHING_FROM = Decimal("80")
_EXCEEDED_FROM = Decimal("100")


class LimitLevel(StrEnum):
    """上限への近さ。境界はちょうど 80.0% で警告、ちょうど 100.0% で超過。"""

    NORMAL = "normal"
    APPROACHING = "approaching"
    EXCEEDED = "exceeded"


_BAR_COLOR: dict[LimitLevel, str] = {
    LimitLevel.NORMAL: "satellite",
    LimitLevel.APPROACHING: "warning",
    LimitLevel.EXCEEDED: "loss",
}

# 文字色は塗りと分ける。通常時の塗りは区分色（暗いワインレッド／紺青）で、
# そのまま文字に使うとカード地に対して 1.5:1 しかなく読めない。
_TEXT_COLOR: dict[LimitLevel, str] = {
    LimitLevel.NORMAL: "text-primary",
    LimitLevel.APPROACHING: "warning",
    LimitLevel.EXCEEDED: "loss",
}


@dataclass(frozen=True)
class SatelliteUsage:
    """使用率の計算結果。available が偽なら数値を一切出さない。"""

    available: bool
    ratio: Decimal | None
    remaining: Decimal | None
    level: LimitLevel | None
    invalid_cost: bool = False

    @property
    def bar_color_token(self) -> str | None:
        return None if self.level is None else _BAR_COLOR[self.level]

    @property
    def text_color_token(self) -> str | None:
        return None if self.level is None else _TEXT_COLOR[self.level]


UNAVAILABLE_USAGE = SatelliteUsage(
    available=False, ratio=None, remaining=None, level=None, invalid_cost=False
)
_INVALID = SatelliteUsage(
    available=False, ratio=None, remaining=None, level=None, invalid_cost=True
)


def satellite_usage(cost_basis: Decimal | None, limit: Decimal) -> SatelliteUsage:
    """使用率(%) = 取得金額 ÷ 上限 × 100、残額 = 上限 − 取得金額。

    判定は丸める前の値で行う。表示側で小数第1位に丸めること。
    """
    if limit <= 0:
        raise ValueError(f"上限は正の値である必要がある（渡された値: {limit}）")
    if cost_basis is None:
        return UNAVAILABLE_USAGE
    if cost_basis < 0:
        return _INVALID

    ratio = cost_basis / limit * _HUNDRED
    if ratio < _APPROACHING_FROM:
        level = LimitLevel.NORMAL
    elif ratio < _EXCEEDED_FROM:
        level = LimitLevel.APPROACHING
    else:
        level = LimitLevel.EXCEEDED

    return SatelliteUsage(
        available=True,
        ratio=ratio,
        remaining=limit - cost_basis,
        level=level,
    )
