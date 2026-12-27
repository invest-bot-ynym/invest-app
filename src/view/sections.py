"""いくつかの画面が共有する、表示用の小さなデータ。

テンプレートはここにある文字列をそのまま出す。テンプレート側で計算・整形・
分岐（基本状態による出し分け）をしない。数値は必ず Python が文字列にする。
"""

from dataclasses import dataclass

from src.view.system_notice import SystemNotice, SystemState


@dataclass(frozen=True)
class NavItem:
    """下のメニューの1項目。全状態で表示し、操作できる。"""

    label: str
    href: str
    is_current: bool


@dataclass(frozen=True)
class LinkView:
    """文 1 つのリンク。"""

    label: str
    href: str


@dataclass(frozen=True)
class LinkChipView:
    """選ぶ帯の 1 つ（枠・期間・入力の種類など）。<a> として描く。"""

    label: str
    href: str
    is_current: bool


@dataclass(frozen=True)
class ErrorCardView:
    message: str
    items: tuple[str, ...]
    no_previous_note: str | None = None

    def __post_init__(self) -> None:
        # ⚠ 検証を notice（プロパティ）に任せない。任せると構築は通って
        # 描画で 500 になり、壊れた値を作った場所と落ちる場所が離れる
        if not self.message:
            raise ValueError("message は必須。記号だけのエラーカードは作れない")

    @property
    def notice(self) -> SystemNotice:
        """記号と色は型が決める。生成側から渡せる経路を作らない。"""
        return SystemNotice(SystemState.ERROR, self.message)
