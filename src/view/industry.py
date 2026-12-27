"""業種の偏りの文。ホームと一覧が共有する。"""

from src.analysis.concentration import Group


def industry_lines(groups: tuple[Group, ...]) -> tuple[str, ...]:
    """組ごとに 1 文。記号と、数え方の添え書きはテンプレートが付ける。"""
    return tuple(
        f"同じ業種の銘柄が {len(group.symbols)} つあります（{'・'.join(group.symbols)}）" for group in groups
    )
