"""次の決算の発表日の推定（作り直し② C 部 Task 3）。先頭の import は標準ライブラリだけ。"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta

# 前に採った日からこの日数以内の提出は、同じ四半期の 2 回目とみなす
_SAME_QUARTER = timedelta(days=45)
# 1 年（52 週。曜日がそろう）
_YEAR = timedelta(days=364)
# 1 年前の発表日から見た、その次の回を探す範囲の終わり（始まりは `_SAME_QUARTER` より後）
_NEXT_QUARTER_END = timedelta(days=140)


def estimate_next_report(filed: Sequence[date]) -> date | None:
    """発表（提出）の日付の並びから、次の発表日を推定する。推定できなければ None。

    最新の発表の約 1 年前の、その次の回の日付に 364 日を足す（1 年前の回そのものは要らない）。
    """
    kept: list[date] = []
    for day in sorted(filed):
        if not kept or day - kept[-1] > _SAME_QUARTER:
            kept.append(day)
    if not kept:
        return None
    year_ago = kept[-1] - _YEAR
    for day in kept:
        if year_ago + _SAME_QUARTER < day <= year_ago + _NEXT_QUARTER_END:
            return day + _YEAR
    return None
