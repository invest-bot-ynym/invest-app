"""買値（1 株の買った値段）からの変化率。

買値はマイクロ単位の整数（1 ドル = 1,000,000）で持つ。率は Fraction のまま返し、
丸めは表示する側が行う。
"""

from decimal import Decimal
from fractions import Fraction

from src.domain.types import Holding

MICROS_PER_DOLLAR = 1_000_000


def pct_from_entry(close: Fraction, entry_price_micros: int | None) -> Fraction | None:
    """終値が買値から何割動いたか（`close / 買値 − 1`。0.1 = +10%）。

    買値が無いか 0 以下なら、率が定義できないので `None`。
    """
    if entry_price_micros is None or entry_price_micros <= 0:
        return None
    return close / Fraction(entry_price_micros, MICROS_PER_DOLLAR) - 1


def holding_pct_from_entry(holding: Holding) -> Decimal | None:
    """持っている銘柄の、買値からの変化を % の数値で返す（+25 なら +25%）。

    株価か買値が無ければ `None`。画面の一覧と並べ替えが同じ値を使う。
    """
    if holding.price is None or holding.entry_price is None:
        return None
    micros = int(holding.entry_price * MICROS_PER_DOLLAR)
    ratio = pct_from_entry(Fraction(holding.price), micros)
    if ratio is None:
        return None
    return Decimal(ratio.numerator * 100) / Decimal(ratio.denominator)
