"""保有銘柄数の上限判定。

サテライト上限（satellite.py）は金額の割合で判定するが、こちらは「数」なので
割合を出さず、到達（count == limit）と超過（count > limit）を区別するだけにする。
"""

from dataclasses import dataclass
from enum import StrEnum


class CountLimitLevel(StrEnum):
    """上限への近さ。数なので「近づいている」は設けない（到達か超過か）。"""

    NORMAL = "normal"
    REACHED = "reached"
    EXCEEDED = "exceeded"


@dataclass(frozen=True)
class HoldingsCountUsage:
    """判定結果。count は DB の行数なので常に分かる（available は持たない）。

    limit が None は「上限を設けない」という決定であって未設定ではない
    （設定仕様 3-1）。そのとき level は None。
    """

    count: int
    limit: int | None
    level: CountLimitLevel | None


def holdings_count_usage(count: int, limit: int | None) -> HoldingsCountUsage:
    if count < 0:
        raise ValueError(f"保有銘柄数は 0 以上である必要がある（渡された値: {count}）")
    if limit is None:
        return HoldingsCountUsage(count=count, limit=None, level=None)
    if count < limit:
        level = CountLimitLevel.NORMAL
    elif count == limit:
        level = CountLimitLevel.REACHED
    else:
        level = CountLimitLevel.EXCEEDED
    return HoldingsCountUsage(count=count, limit=limit, level=level)
