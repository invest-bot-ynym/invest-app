"""材料の値の書き方（設計 4 章）。画面のものさし・合図の根拠・仮説の数字が、同じ書き方を使う。"""

from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction

from src.view import format as fmt

MISSING = "? データ不足"
CORE_PRECURSOR_NOTE = "減配の予兆は、過去のデータで外れが多かったので、合図にしていません"


def _decimal(value: Fraction) -> Decimal:
    return Decimal(value.numerator) / Decimal(value.denominator)


def percent_text(value: Fraction | None, *, signed: bool = False) -> str:
    """小数第 1 位までの %。`signed` は増減を表す値（+ も付ける）。"""
    if value is None:
        return MISSING
    number = _decimal(value * 100)
    return fmt.signed_percent(number) if signed else fmt.percent(number)


def times_text(value: Fraction | None) -> str:
    """小数第 1 位までの「1.8 倍」。"""
    if value is None:
        return MISSING
    amount = _decimal(value).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    sign = fmt.MINUS if amount < 0 else ""
    return f"{sign}{abs(amount)} 倍"
