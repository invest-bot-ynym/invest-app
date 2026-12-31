"""「値段の高さ」の文（銘柄の画面の「業績」の中。設計 30 章）。参考の表示で、条件にも合図にも使わない。"""

from dataclasses import dataclass
from datetime import date

from src.market.price_selection import CORE_CAP
from src.view import format as fmt

_CAUTIONS = (
    "PER は、株価が 1 株利益の何倍か。利益が一時的に減った年は、高く見えます。低いだけでは、上がる理由になりません",
)
_MISSING = "? まだ出せていません"
_MISSING_NOTE = (
    f"毎日調べるのは、core の候補を増配の年数の順に並べた上の {CORE_CAP} 社だけです。"
    "黒字の決算が 2 年分そろわない会社も出せません"
)
_HELD_MISSING_NOTE = "通年の決算が今は赤字か、黒字の決算と株価がまだ 2 年分そろっていません"


@dataclass(frozen=True)
class ValuationView:
    line: str
    notes: tuple[str, ...]


def valuation_text(share: int) -> str:
    """半分に満たないときは「低かった日は 34% だけ」と言う（「34% の日より高い」と書くと、高いように読める）。

    100 から引いて「66% の日より低い」とは言わない。残りには、PER が今と同じ日も入っている。
    """
    if share == 0:
        return "この 3 年で、PER が今より低かった日は、ほぼありません"
    if share < 50:
        return f"この 3 年で、PER が今より低かった日は {share}% だけです"
    if share == 100:
        return "この 3 年のほぼどの日より、PER が高い"
    return f"この 3 年の {share}% の日より、PER が高い"


def build_valuation(
    found: tuple[date, int | None] | None, *, is_held: bool, today: date
) -> ValuationView | None:
    """`found` は（取引日, 割合）。候補は毎日の処理の一式の値、持っている銘柄は端末で計算した値。

    None なら何も出さない（候補は前の形式の一式、持っている銘柄は株価がまだ無い）。
    """
    if found is None:
        return None
    day, share = found
    if share is None:
        return ValuationView(_MISSING, (_HELD_MISSING_NOTE if is_held else _MISSING_NOTE,))
    return ValuationView(
        valuation_text(share), (f"{fmt.day_label(day, today=today)}の終値と、通年の決算から", *_CAUTIONS)
    )
