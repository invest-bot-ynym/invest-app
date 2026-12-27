"""ホームの基本状態。

`src/view/home.py` が状態ごとに出す物を決め、テンプレートは、渡された物を決まった順に並べるだけにする。
"""

from dataclasses import dataclass
from enum import StrEnum

from src.domain.types import PortfolioSnapshot


class BaseState(StrEnum):
    """基本状態。1つだけ選ぶ。"""

    LOADING = "loading"
    EMPTY = "empty"
    ERROR = "error"
    NORMAL = "normal"


@dataclass(frozen=True)
class ScreenState:
    base: BaseState


def resolve_screen_state(snapshot: PortfolioSnapshot) -> ScreenState:
    """基本状態を1つ決める。上から順に見て、最初に当てはまったものを採る。

    empty の条件は「取得に成功したうえで保有0件」なので、先に「取得に成功したか」を見る。
    """
    if snapshot.is_loading:
        return ScreenState(BaseState.LOADING)

    if not snapshot.base_data_readable:
        return ScreenState(BaseState.ERROR)

    if not snapshot.holdings:
        return ScreenState(BaseState.EMPTY)

    return ScreenState(BaseState.NORMAL)
