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

    終値も買値も、判定の行の日の株数の基準で比べる（分割をまたいでも狂わない）。
    どちらかが無ければ `None`。画面の一覧と並べ替えが同じ値を使う。
    """
    signals = holding.signals
    if signals is None or signals.close is None or signals.entry_value is None:
        return None
    if signals.entry_value <= 0:
        return None
    ratio = Fraction(signals.close) / Fraction(signals.entry_value) - 1
    return Decimal(ratio.numerator * 100) / Decimal(ratio.denominator)
