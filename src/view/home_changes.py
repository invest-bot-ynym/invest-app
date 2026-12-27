"""ホームの「前回比」: 前の判定から、合図が変わった銘柄だけを、前と今で並べる。

変わった・変わっていない・前の判定が無い・読めない、の 4 つを言い分ける。
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from src.domain.types import Holding
from src.storage.judged_rows import JudgedRows
from src.view import format as fmt
from src.view.turns import TurnView, build_turn, state_pairs


@dataclass(frozen=True)
class HomeTurnView:
    ticker: str
    name: str
    href: str
    turn: TurnView


@dataclass(frozen=True)
class HomeChangesView:
    rows: tuple[HomeTurnView, ...] = ()
    message: str | None = None


def build_home_changes(
    found: Sequence[tuple[Holding, JudgedRows]] | None, *, today: date
) -> HomeChangesView:
    """`found` の None は「読めなかった」。"""
    if found is None:
        return HomeChangesView(message="前の判定を読めませんでした")
    rows: list[HomeTurnView] = []
    days: list[date] = []
    for holding, judged in found:
        if judged.row is None or judged.previous is None:
            continue
        days.append(judged.previous.trade_date)
        pairs = state_pairs(judged.row, judged.previous)
        if all(before == state for _, before, state in pairs):
            continue
        rows.append(
            HomeTurnView(
                holding.ticker,
                holding.name,
                f"/holdings/{holding.ticker}",
                build_turn(
                    judged.row,
                    judged.previous,
                    holding.segment,
                    entry_micros=judged.entry_micros,
                    previous_entry_micros=judged.previous_entry_micros,
                    today=today,
                ),
            )
        )
    if rows:
        return HomeChangesView(tuple(rows))
    if not days:
        return HomeChangesView(message="前の判定がまだありません")
    day = fmt.day_label(max(days), today=today)
    return HomeChangesView(message=f"{day}の判定から、変わった合図はありません")
