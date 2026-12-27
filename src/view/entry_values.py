"""保有銘柄の「買った日」と「1 株の買値」の表示。詳細の「メモ」に出す。

入れる場所は「入力」の画面（`src/view/inputs.py`）で、まだの欄の決め方もそちらに合わせる
（core の買った日と、rotation のほかの買値は任意）。
"""

from src.analysis.segments import Segment
from src.domain.types import EntryPriceSource, Holding
from src.view import format as fmt

# 買値の「参考」の印。約定（実際に買った値段）でない買値に付ける
REFERENCE_MARK = "（参考）"

_MISSING = "? 未入力"
_NONE = "なし"


def detail_entry_rows(holding: Holding) -> tuple[tuple[str, str], ...]:
    """銘柄の詳細の「メモ」に出す、買った日と買値。"""
    day = holding.entry_date
    if day is not None:
        day_text = f"{day.year}年{fmt.month_day(day)}"
    else:
        day_text = _NONE if holding.segment is Segment.CORE else _MISSING
    if holding.entry_price is not None:
        price_text = fmt.unit_price(holding.entry_price)
        if holding.entry_price_source is not EntryPriceSource.FILL:
            price_text += REFERENCE_MARK
    else:
        price_text = _MISSING if holding.segment is Segment.ROTATION else _NONE
    return (("買った日", day_text), ("1 株の買値", price_text))
