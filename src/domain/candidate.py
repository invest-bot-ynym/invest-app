"""要調査銘柄の計算。いまは想定買値との差だけ。仕様 6-2。

「到達済み」を負の率で表さない。-3.2% を見て「もう買える」と読み替える
作業をユーザーにさせないため、reached を独立した真偽値で持つ。

丸めない。丸めるのは表示側（src/view/）の仕事で、並べ替えは丸める前の値で行う。
"""

from dataclasses import dataclass
from decimal import Decimal

_HUNDRED = Decimal("100")


@dataclass(frozen=True)
class BuyPriceGap:
    """現在値と想定買値の差。

    available が偽なら reached は必ず False、difference と ratio は必ず None。
    ここを緩めると、表示側が「到達済み」を誤って出す。
    """

    available: bool
    reached: bool
    difference: Decimal | None
    ratio: Decimal | None


_UNAVAILABLE = BuyPriceGap(
    available=False, reached=False, difference=None, ratio=None
)


def buy_price_gap(price: Decimal | None, target: Decimal | None) -> BuyPriceGap:
    """差(USD)と率(%)を出す。ratio の単位はパーセント（4.2 が 4.2%）。

    次のいずれかなら available=False にする。
    - どちらかが None
    - どちらかが 0 以下（株価に負値もゼロも無い。0 は除算もできない）
    """
    if price is None or target is None:
        return _UNAVAILABLE
    if price <= 0 or target <= 0:
        return _UNAVAILABLE

    difference = price - target
    return BuyPriceGap(
        available=True,
        # ちょうど買値は「到達済み」。「あと0%」と出さない
        reached=price <= target,
        difference=difference,
        ratio=difference / target * _HUNDRED,
    )
