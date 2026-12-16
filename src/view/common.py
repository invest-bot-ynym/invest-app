"""画面をまたいで共通する、View の組み立て用の型。

⚠ **`dict(...)` で共通引数をまとめて `**` 展開しない。**
`dict(...)` は値の型がばらつくと `dict[str, object]` に推論され、
`object` は個々のフィールド型へ代入できないため、展開のたびに
全フィールド分の型エラーが出る（2026-09-08 に実測で171件）。

TypedDict ならキーごとに型を持つので、型チェッカーが `**` 展開を
引数と正しく突き合わせられる。**共通引数は必ずここの型を使うこと。**
"""

from typing import TypedDict

from src.domain.list_state import ListState
from src.domain.screen_state import ScreenState, Section
from src.view.sections import NavItem


class ListCommon(TypedDict):
    """一覧系の画面（検証記録・保有・スクリーニング）が共通で持つ引数。"""

    state: ListState
    nav: tuple[NavItem, ...]
    updated_at_text: str | None
    is_sample: bool


class SettingsCommon(ListCommon):
    """設定画面。一覧系に保存通知を足したもの。"""

    saved_text: str | None


class HomeCommon(TypedDict):
    """ホーム画面。状態が `ScreenState` で、表示する節の一覧を持つ点が一覧系と違う。"""

    state: ScreenState
    sections: tuple[Section, ...]
    nav: tuple[NavItem, ...]
    updated_at_text: str | None
    is_sample: bool
