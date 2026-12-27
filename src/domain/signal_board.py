"""画面が使う合図の入力の型と、ホームに出すものの決まり（作り直し② B 部 Task 10）。

何を出すか・どの順に並べるか・何を「まだ判定できていない」と数えるかをここに集める。
文は `src/view/signal_text.py`、DB からの組み立ては `src/storage/portfolio.py` が持つ。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from enum import IntEnum, StrEnum
from typing import TYPE_CHECKING

from src.analysis.segments import Segment
from src.analysis.signals import NO_THESIS, SELL_KINDS, SignalKind
from src.market import us_market_calendar

if TYPE_CHECKING:
    from src.domain.types import Holding


# 仮説の 2 種別。待ち・未設定・見張れない・止めているは欠けとして数えない（`is_quiet_thesis`）
THESIS_KINDS = frozenset({SignalKind.THESIS_BROKEN, SignalKind.THESIS_STALLED})
# 公開の財務で決まる見直しの合図。AI に渡す本文に状態が載るので、「この合図について」聞ける
ASKABLE_KINDS = THESIS_KINDS | {SignalKind.GROWTH_WORSE, SignalKind.DIVIDEND_CUT}

_KIND_ORDER = tuple(SignalKind)


class ShownState(StrEnum):
    FIRED = "fired"
    CLEAR = "clear"
    PENDING = "pending"
    UNKNOWN = "unknown"
    OFF = "off"  # 設定で止めている


OPEN_STATES = (ShownState.PENDING, ShownState.UNKNOWN)


class WaitReason(StrEnum):
    FETCHING = "fetching"  # PENDING。最新の取引日までの株価をまだ取っていない
    BEFORE_ENTRY = "before_entry"  # PENDING。持ち始めた日の株価がまだ無い
    MISSING_BAR = "missing_bar"  # UNKNOWN。取り終えたのに、その日の足が無い
    JUMP = "jump"  # UNKNOWN。株価が大きく動き、次の取引日を待っている
    NOT_COVERED = "not_covered"  # UNKNOWN。株価の対象外
    INPUT = "input"  # UNKNOWN。足りない入力がある（missing に名前）
    NEXT_REPORT = "next_report"  # PENDING。仮説の合図が、次の決算を待っている


@dataclass(frozen=True)
class ShownSignal:
    state: ShownState
    reason: WaitReason | None = None
    day: date | None = None  # MISSING_BAR・JUMP の日
    missing: str = ""
    evidence: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class OpenEvent:
    """今の回の合図の記録 1 件（画面に要る列だけ）。"""

    event_id: int
    kind: SignalKind
    occurred_on: date
    found_on: date
    stage: int
    resolved_on: date | None
    decision: str | None
    decided_on: date | None  # 日本の日付
    settings: Mapping[str, object]
    evidence: Mapping[str, str]


@dataclass(frozen=True)
class HoldingSignals:
    trade_date: date | None  # 最新の判定の行の取引日（行が無ければ None）
    close: Decimal | None  # その行の終値
    entry_value: Decimal | None  # 買値を、その行の日の基準（分割）に直した値
    high: Decimal | None
    states: Mapping[SignalKind, ShownSignal]  # その枠・種類に当てる種別（kinds_for）全部
    open_events: tuple[OpenEvent, ...]  # 今の run_no の合図の記録全部（新しい順）
    # 枠を付け替えた保有。線と日数の起点が、買った日と買値ではなく、付け替えた日とその日の終値になる
    rebased: bool = False
    high_date: date | None = None  # high を付けた日


class ActionRank(IntEnum):
    SELL = 0
    SELL_DECIDED = 1
    SELL_KEPT = 2
    REVIEW = 3


@dataclass(frozen=True)
class Action:
    ticker: str
    segment: Segment
    rank: ActionRank
    event: OpenEvent
    recovered: bool
    late: bool
    rebased: bool = False


@dataclass(frozen=True)
class Undecided:
    ticker: str
    signal: ShownSignal
    kinds: tuple[SignalKind, ...]


@dataclass(frozen=True)
class SignalBoard:
    actions: tuple[Action, ...]
    undecided: tuple[Undecided, ...]
    sell_lines_open: int  # 売りの線が PENDING・UNKNOWN の銘柄の数
    not_current: int  # 判定する種別があり、行の取引日が expected_day より前か、行の無い銘柄の数
    expected_day: date

    @property
    def sell_lines_complete(self) -> bool:
        return self.sell_lines_open == 0


def _rank(event: OpenEvent) -> ActionRank | None:
    """記録を行動に出すか。出さないもの（履歴だけに残すもの）は None。"""
    if event.decision == "sell":
        return ActionRank.SELL_DECIDED
    if event.kind in SELL_KINDS:
        if event.decision is None:
            return ActionRank.SELL
        if event.decision == "keep" and event.resolved_on is None:
            return ActionRank.SELL_KEPT
        return None
    if event.decision is None and event.resolved_on is None:
        return ActionRank.REVIEW
    return None


def _order(action: Action) -> tuple[int, int, str, int, int]:
    return (
        action.rank,
        -action.event.occurred_on.toordinal(),
        action.ticker,
        _KIND_ORDER.index(action.event.kind),
        -action.event.stage,
    )


def actions_for(holding: Holding) -> tuple[Action, ...]:
    """1 銘柄ぶんの行動。総合の状態も同じ関数を使う。

    種別ごとにいちばん新しい合図だけを見る。ただし「売る」と判断した合図は、新しくなくても出す。
    """
    signals = holding.signals
    if signals is None:
        return ()
    latest: dict[SignalKind, OpenEvent] = {}
    for event in signals.open_events:
        current = latest.get(event.kind)
        if current is None or (event.occurred_on, event.stage) > (current.occurred_on, current.stage):
            latest[event.kind] = event

    actions: list[Action] = []
    for event in signals.open_events:
        if event.decision != "sell" and latest[event.kind] is not event:
            continue
        rank = _rank(event)
        if rank is None:
            continue
        sell = event.kind in SELL_KINDS
        actions.append(
            Action(
                ticker=holding.ticker,
                segment=holding.segment,
                rank=rank,
                event=event,
                recovered=sell and event.resolved_on is not None,
                # 見つけた日が、発生日の翌取引日より後
                late=sell
                and len(us_market_calendar.trading_days(event.occurred_on, event.found_on)) > 1,
                rebased=signals.rebased,
            )
        )
    return tuple(sorted(actions, key=_order))


def is_quiet_thesis(kind: SignalKind, shown: ShownSignal) -> bool:
    """仮説の 2 種別のうち、欠けとして数えないもの。

    待ちは数か月続き、未設定・見張れない・止めているは待っても変わらないので、数えると本当の欠けが埋もれる。
    """
    if kind not in THESIS_KINDS:
        return False
    return (
        shown.state is ShownState.OFF
        or (shown.state is ShownState.PENDING and shown.reason is WaitReason.NEXT_REPORT)
        or shown.missing == NO_THESIS
        or "unwatchable" in shown.evidence
    )


def undecided_for(holding: Holding) -> tuple[Undecided, ...]:
    """1 銘柄ぶんの、まだ判定できていないもの。理由が同じ種別を 1 件にまとめる。"""
    signals = holding.signals
    if signals is None:
        return ()
    groups: dict[tuple[object, ...], tuple[ShownSignal, list[SignalKind]]] = {}
    for kind in _KIND_ORDER:
        shown = signals.states.get(kind)
        if shown is None or shown.state not in OPEN_STATES or is_quiet_thesis(kind, shown):
            continue
        key = (shown.state, shown.reason, shown.day, shown.missing)
        groups.setdefault(key, (shown, []))[1].append(kind)
    return tuple(Undecided(holding.ticker, shown, tuple(kinds)) for shown, kinds in groups.values())


def is_sell_line_open(holding: Holding) -> bool:
    """売りの合図を、まだ判定できていないか。まだ組んでいない銘柄は、枠で決める。"""
    if holding.signals is None:
        return holding.segment is Segment.ROTATION
    return any(
        kind in SELL_KINDS and shown.state in OPEN_STATES
        for kind, shown in holding.signals.states.items()
    )


def build_board(holdings: Sequence[Holding], *, expected_day: date) -> SignalBoard:
    actions: list[Action] = []
    undecided: list[Undecided] = []
    sell_lines_open = 0
    not_current = 0
    for holding in sorted(holdings, key=lambda h: h.ticker):
        sell_lines_open += is_sell_line_open(holding)
        signals = holding.signals
        if signals is None:
            # まだ組んでいない。「することは無い」と言わないよう、判定できていない側に数える
            not_current += 1
            continue
        actions.extend(actions_for(holding))
        undecided.extend(undecided_for(holding))
        # 判定する種別が無い銘柄（core の ETF）は、行が古くても判定待ちではない
        judged = any(kind not in THESIS_KINDS for kind in signals.states)
        not_current += judged and (
            signals.trade_date is None or signals.trade_date < expected_day
        )
    return SignalBoard(
        actions=tuple(sorted(actions, key=_order)),
        undecided=tuple(undecided),
        sell_lines_open=sell_lines_open,
        not_current=not_current,
        expected_day=expected_day,
    )
