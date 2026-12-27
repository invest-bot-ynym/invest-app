"""画面の枠: 見出しの行・下のメニュー・「AI 解説」。全部の画面が `frame` として持つ。

ここを 1 か所にするのは、画面を増やすときに「片方のリストだけ直してもう片方を忘れる」事故を防ぐため。
項目の順序はそのまま表示順になる。
"""

from dataclasses import dataclass
from enum import StrEnum

from src.view.sections import LinkChipView, NavItem

ASK_PATH = "/ask"
# 3 社に資料と数字の説明を頼む画面の名前（2026-12-25 に「AI に聞く」から替えた）。
# 殻のメニュー（`web/shell/30-requests.js`）にも同じ語があり、`tests/test_shell_nav_items.py` が照らす
ASK_LABEL = "AI 解説"


class Tab(StrEnum):
    """画面がどのタブのものか。値は、画面の色（`data-tone`）の名前。"""

    HOME = "naruhodo"
    STOCKS = "mitsurugi"
    PICKS = "chihiro"
    RECORDS = "mayoi"
    SETTINGS = "odoroki"
    ASK = "kokone"


NAV_ITEMS: tuple[tuple[str, str], ...] = (
    ("ホーム", "/"),
    ("銘柄", "/holdings"),
    ("候補", "/screening"),
    ("記録", "/history"),
    ("入力", "/settings"),  # 打ち込む欄への入口を集めた画面。株とシステムの 2 つに分かれる（`InputHalf`）
)
_NAV_TABS = (Tab.HOME, Tab.STOCKS, Tab.PICKS, Tab.RECORDS, Tab.SETTINGS)


class InputHalf(StrEnum):
    """「入力」のタブの 2 つの側。値はアドレス。株の入力とシステムの入力を混ぜない（2026-12-25 ynym）。"""

    STOCKS = "/settings"
    SYSTEM = "/system"


_HALF_LABEL = {InputHalf.STOCKS: "株", InputHalf.SYSTEM: "システム"}


def input_halves(current: InputHalf) -> tuple[LinkChipView, ...]:
    """「入力」の画面の上の帯。"""
    return tuple(LinkChipView(label, half.value, half is current) for half, label in _HALF_LABEL.items())


def build_nav(tab: Tab) -> tuple[NavItem, ...]:
    """下のメニュー。「AI 解説」の画面では、どれも選ばれない。"""
    return tuple(
        NavItem(label=label, href=href, is_current=own is tab)
        for (label, href), own in zip(NAV_ITEMS, _NAV_TABS, strict=True)
    )


@dataclass(frozen=True)
class FrameView:
    tab: Tab
    title: str  # 画面の名前。銘柄の画面では会社の名前か、何をする画面か
    back_href: str | None = None  # 「‹」の行き先（来た画面が分からないとき）。タブの先頭の画面は None
    ticker: str | None = None
    end_text: str | None = None  # 見出しの行の右端（枠の名前・基準の日・数）
    ask_href: str = ASK_PATH
    ask_label: str = ASK_LABEL
    # 主役（ゲージ）のある画面。見出し（h1）は主役が持つので、見出しの行では付けない
    has_hero: bool = False

    @property
    def nav(self) -> tuple[NavItem, ...]:
        return build_nav(self.tab)

    @property
    def is_ask(self) -> bool:
        return self.tab is Tab.ASK


def prompt_href(ticker: str, *, is_etf: bool = False) -> str:
    """銘柄の画面の「AI 解説」の行き先。ETF には本文が無いので、入口の画面へ行く。"""
    return ASK_PATH if is_etf else f"/holdings/{ticker}/prompt"
