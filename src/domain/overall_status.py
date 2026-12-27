"""銘柄の総合状態（作り直し② B 部）。ゲージと一覧の行が同じ判定を使う。

状態は1つだけなので、上から順に評価し、最初に当てはまったところで止める。
売りの合図と、売りの線が判定できないことを、見直しの合図より上に置く。

評価損益はここに含めない。損益は買値比の数値と記号で出ており、総合状態はそれとは別の軸を表す。
"""

from enum import StrEnum

from src.analysis.signals import SELL_KINDS
from src.domain.signal_board import (
    ActionRank,
    ShownState,
    actions_for,
    is_quiet_thesis,
)
from src.domain.types import Holding


class OverallState(StrEnum):
    SELL = "sell"
    SELL_PENDING = "sell_pending"  # 売りの線が判定待ち
    SELL_UNKNOWN = "sell_unknown"  # 売りの線を判定できない
    REVIEW = "review"
    PENDING = "pending"
    UNKNOWN = "unknown"
    CONFIRMED = "confirmed"  # 当たっている見直しの合図を確認済み
    NONE = "none"
    NO_DATA = "no_data"  # 合図をまだ組んでいない


def overall_state(holding: Holding) -> OverallState:
    """総合状態を1つ返す。"""
    signals = holding.signals
    if signals is None:
        return OverallState.NO_DATA

    actions = actions_for(holding)
    if any(
        a.rank in (ActionRank.SELL, ActionRank.SELL_KEPT)
        or (a.rank is ActionRank.SELL_DECIDED and a.event.kind in SELL_KINDS)
        for a in actions
    ):
        return OverallState.SELL

    sell_lines = {s.state for k, s in signals.states.items() if k in SELL_KINDS}
    if ShownState.PENDING in sell_lines:
        return OverallState.SELL_PENDING
    if ShownState.UNKNOWN in sell_lines:
        return OverallState.SELL_UNKNOWN

    # ここまで来て残る行動は、見直しの種別のもの（REVIEW か、売ると判断したもの）
    if actions:
        return OverallState.REVIEW

    others = {
        k: s.state
        for k, s in signals.states.items()
        if k not in SELL_KINDS and not is_quiet_thesis(k, s)
    }
    if ShownState.PENDING in others.values():
        return OverallState.PENDING
    if ShownState.UNKNOWN in others.values():
        return OverallState.UNKNOWN
    if ShownState.FIRED in others.values():
        return OverallState.CONFIRMED
    return OverallState.NONE
