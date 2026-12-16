"""ボトムナビの項目と組み立て。home / holdings / settings で共有する。

ここを1箇所にするのは、画面を増やすときに「片方のリストだけ直して
もう片方を忘れる」事故を防ぐため。項目の順序はそのまま表示順になる。
"""

from src.view.sections import NavItem

NAV_ITEMS: tuple[tuple[str, str], ...] = (
    ("法廷", "/"),
    ("保有・候補", "/holdings"),
    ("銘柄捜査", "/screening"),
    ("検証記録", "/history"),
    ("資料室", "/settings"),
)


def build_nav(current_path: str) -> tuple[NavItem, ...]:
    return tuple(
        NavItem(label=label, href=href, is_current=href == current_path)
        for label, href in NAV_ITEMS
    )
