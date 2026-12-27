"""状態を表す表示部品。

「状態バッジは記号なしでは作れない構造にする」への対応。
記号は Status から一意に決まり、呼び出し側から個別に渡せない。
そうしないと、実装や修正のたびに記号の付け忘れが起きる。

Status は投資判断の状態だけを表す。読み込み中・通信失敗といったシステムの状態は
別の仕組み（`system_notice.py`）が持ち、ここには入れない。
"""

from dataclasses import dataclass
from enum import StrEnum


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


@dataclass(frozen=True)
class StatusBadge:
    """状態バッジ。status と label の両方が無いと作れない。"""

    status: Status
    label: str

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
