"""状態を表す表示部品。

HOME_SCREEN.md 11章「状態バッジは記号なしでは作れない構造にする」への対応。
記号・色・読み上げ名は Status から一意に決まり、呼び出し側から個別に渡せない。
そうしないと、実装や修正のたびに記号の付け忘れが起きる。

Status は投資判断の状態だけを表す。読み込み中・通信失敗といったシステムの状態は
別の仕組みが持ち、ここには入れない。
"""

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from src.view import format as fmt


class Status(StrEnum):
    """投資判断の状態。この5つ以外を作らない。"""

    IMPROVED = "improved"
    UNCHANGED = "unchanged"
    CAUTION = "caution"
    WORSENED = "worsened"
    MISSING = "missing"


_SYMBOL: dict[Status, str] = {
    Status.IMPROVED: "▲",
    Status.UNCHANGED: "－",
    Status.CAUTION: "!",
    Status.WORSENED: "▼",
    Status.MISSING: "?",
}

# 日本式の配色。改善が赤、悪化が緑（DESIGN_TOKENS.md「損益の色は日本式」）
_COLOR: dict[Status, str] = {
    Status.IMPROVED: "gain",
    Status.UNCHANGED: "text-secondary",
    Status.CAUTION: "warning",
    Status.WORSENED: "loss",
    Status.MISSING: "neutral",
}

# 記号は読み上げで意味が伝わらないため、状態名を語で言い直す
_READING: dict[Status, str] = {
    Status.IMPROVED: "改善",
    Status.UNCHANGED: "変化なし",
    Status.CAUTION: "注意",
    Status.WORSENED: "悪化",
    Status.MISSING: "データ不足",
}


@dataclass(frozen=True)
class StatusBadge:
    """状態バッジ。status と label の両方が無いと作れない。"""

    status: Status
    label: str
    prefix: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.status, Status):
            raise TypeError(
                f"status は Status のメンバーだけを受け付ける（渡された値: {self.status!r}）"
            )
        if not self.label:
            raise ValueError("label は必須。記号だけのバッジは作れない")

    @property
    def symbol(self) -> str:
        return _SYMBOL[self.status]

    @property
    def color_token(self) -> str:
        return _COLOR[self.status]

    @property
    def text(self) -> str:
        """画面に出す文字列。記号は先頭に1個だけ。"""
        return f"{self.prefix}{self.symbol} {self.label}"

    @property
    def screen_reader_label(self) -> str:
        """読み上げ用。記号ではなく状態名を語で伝える。"""
        reading = _READING[self.status]
        if self.label == reading:
            return reading
        return f"{reading}、{self.label}"


@dataclass(frozen=True)
class SignedAmountView:
    """損益のように「記号 ＋ 符号つきの数値」で見せるもの。"""

    text: str
    color_token: str
    screen_reader_label: str


def _status_for(amount: Decimal) -> Status:
    if amount > 0:
        return Status.IMPROVED
    if amount < 0:
        return Status.WORSENED
    return Status.UNCHANGED


def signed_amount_view(amount: Decimal, ratio: Decimal | None) -> SignedAmountView:
    """▲ +$1,983.00 (+7.5%) の形を作る。記号は先頭に1個だけ置く。"""
    status = _status_for(amount)
    body = fmt.signed_money(amount)
    reading_parts = [_READING[status], fmt.money_reading(amount)]
    if ratio is not None:
        body = f"{body} ({fmt.signed_percent(ratio)})"
        reading_parts.append(fmt.percent_reading(ratio))
    return SignedAmountView(
        text=f"{_SYMBOL[status]} {body}",
        color_token=_COLOR[status],
        screen_reader_label="、".join(reading_parts),
    )


def missing_amount_view() -> SignedAmountView:
    """値そのものを取得できていないとき。0 と混同させない。"""
    badge = StatusBadge(status=Status.MISSING, label="データ不足")
    return SignedAmountView(
        text=badge.text,
        color_token=badge.color_token,
        screen_reader_label=badge.screen_reader_label,
    )
