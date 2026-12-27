"""銘柄カードの総合状態（作り直し② B 部）。

バッジは1つだけなので、上から順に評価し、最初に当てはまったところで止める。
売りの合図と、売りの線が判定できないことを、見直しの合図より上に置く。

評価損益はここに含めない。損益はカード右上に数値と記号で出ており、総合状態はそれとは別の軸を表す。
"""

from src.analysis.signals import SELL_KINDS
from src.domain.signal_board import (
    ActionRank,
    ShownState,
    actions_for,
    is_quiet_thesis,
)
from src.domain.types import Holding
from src.view.badge import Status, StatusBadge

_PREFIX = "総合："


def _badge(status: Status, label: str) -> StatusBadge:
    return StatusBadge(status, label, prefix=_PREFIX)


def overall_status(holding: Holding) -> StatusBadge:
    """総合状態を1つ返す。prefix「総合：」を必ず付ける。"""
    signals = holding.signals
    if signals is None:
        return _badge(Status.MISSING, "データ不足")

    actions = actions_for(holding)
    if any(
        a.rank in (ActionRank.SELL, ActionRank.SELL_KEPT)
        or (a.rank is ActionRank.SELL_DECIDED and a.event.kind in SELL_KINDS)
        for a in actions
    ):
        return _badge(Status.CAUTION, "売りの合図")

    sell_lines = {s.state for k, s in signals.states.items() if k in SELL_KINDS}
    if ShownState.PENDING in sell_lines:
        return _badge(Status.MISSING, "判定待ち（株価待ち）")
    if ShownState.UNKNOWN in sell_lines:
        return _badge(Status.MISSING, "売りの線を判定できません")

    # ここまで来て残る行動は、見直しの種別のもの（REVIEW か、売ると判断したもの）
    if actions:
        return _badge(Status.CAUTION, "見直しの合図")

    others = {
        k: s.state
        for k, s in signals.states.items()
        if k not in SELL_KINDS and not is_quiet_thesis(k, s)
    }
    if ShownState.PENDING in others.values():
        return _badge(Status.MISSING, "判定待ち（株価待ち）")
    if ShownState.UNKNOWN in others.values():
        return _badge(Status.MISSING, "一部を判定できません")
    if ShownState.FIRED in others.values():
        return _badge(Status.UNCHANGED, "確認済みの合図あり")
    return _badge(Status.UNCHANGED, "合図なし")
