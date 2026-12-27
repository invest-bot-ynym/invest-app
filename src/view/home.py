"""ホームの組み立て。形は `docs/design/2026-12-25-p4-parts.md` の 3-1。

順: 主役（いちばん上の行動）→ ほかの合図 → 判定待ち → AI 解説 → 前回比 → 保有銘柄 → 候補。
計算はすべて `src.domain` が行い、ここは文と並びを決める。テンプレートは、渡された物を並べるだけ。
"""

from collections.abc import Sequence
from dataclasses import dataclass

from src.domain.clock import today_jst
from src.domain.labels import SEGMENT_LABEL, SIGNAL_KIND_LABEL
from src.domain.screen_state import BaseState, ScreenState, resolve_screen_state
from src.domain.signal_board import (
    Action,
    SignalBoard,
    Undecided,
    WaitReason,
    build_board,
)
from src.domain.types import Holding, PortfolioSnapshot
from src.market.candidate_list import CandidateCounts
from src.storage.ask_scenes import AskReason, AskScene
from src.storage.judged_rows import JudgedRows
from src.view import format as fmt
from src.view.hero import HeroView, empty_hero, error_hero, home_hero, loading_hero
from src.view.home_changes import HomeChangesView, build_home_changes
from src.view.nav import FrameView, Tab
from src.view.signal_text import MAX_SENTENCE, action_text, undecided_text
from src.view.stock_row import (
    PctView,
    StockRowView,
    entry_pct,
    holding_notes,
    ordered,
    stock_row,
)


@dataclass(frozen=True)
class SignalRowView:
    """主役に出していない合図 1 つ。"""

    ticker: str
    name: str
    href: str
    pct: PctView
    what: str
    next_step: str


@dataclass(frozen=True)
class NoteRowView:
    """銘柄の記号と 1 文。押すと、それを済ませる画面へ行く。"""

    ticker: str
    text: str
    href: str
    note: str | None = None


@dataclass(frozen=True)
class HoldingLineView:
    row: StockRowView
    segment: str


@dataclass(frozen=True)
class HomeView:
    state: ScreenState
    frame: FrameView
    hero: HeroView
    is_sample: bool
    signals: tuple[SignalRowView, ...] = ()
    waiting_text: str | None = None
    undecided: tuple[NoteRowView, ...] = ()
    ask: tuple[NoteRowView, ...] = ()
    changes: HomeChangesView | None = None
    holdings: tuple[HoldingLineView, ...] = ()
    holding_notes: tuple[str, ...] = ()
    candidates_text: str | None = None
    is_behind: bool = False  # 乗換の直近の売買が VTI に負けている（成績の画面への板を出す）
    error_items: tuple[str, ...] = ()
    last_read_text: str | None = None  # 読めないときの、前に読めた時点


def build_home(
    snapshot: PortfolioSnapshot,
    *,
    brake_behind: bool = False,
    candidates: CandidateCounts | None = None,
    ask_scenes: tuple[AskScene, ...] = (),
    judged: Sequence[tuple[Holding, JudgedRows]] | None = (),
) -> HomeView:
    """`candidates` の None は「候補のデータを読めない」、`judged` の None は「前の判定を読めない」。"""
    state = resolve_screen_state(snapshot)
    frame = FrameView(Tab.HOME, "ホーム", has_hero=True)
    today = snapshot.today or today_jst()

    if state.base is BaseState.LOADING:
        return HomeView(state, frame, loading_hero(), snapshot.is_sample)
    if state.base is BaseState.EMPTY:
        return HomeView(
            state, frame, empty_hero(), snapshot.is_sample, is_behind=brake_behind
        )
    if state.base is BaseState.ERROR:
        previous = snapshot.previous
        return HomeView(
            state,
            frame,
            error_hero(),
            snapshot.is_sample,
            error_items=snapshot.error_unavailable_items,
            last_read_text="前に読めたデータもありません"
            if previous is None
            else f"前に読めたのは {fmt.day_and_time(previous.as_of, today=today)} です",
        )

    board = build_board(snapshot.holdings, expected_day=snapshot.expected_day or today)
    return HomeView(
        state,
        frame,
        home_hero(snapshot, board),
        snapshot.is_sample,
        signals=_signal_rows(board.actions[1:], snapshot.holdings),
        waiting_text=_waiting_text(board),
        undecided=_undecided_rows(snapshot, board),
        ask=tuple(_ask_row(scene) for scene in ask_scenes),
        # 見本の表示には、保存した判定が無い
        changes=None if snapshot.is_sample else build_home_changes(judged, today=today),
        holdings=tuple(
            HoldingLineView(
                stock_row(holding, snapshot.settings, today=today), SEGMENT_LABEL[holding.segment]
            )
            for holding in ordered(snapshot.holdings, snapshot.settings)
        ),
        holding_notes=holding_notes(snapshot),
        candidates_text=_candidates_text(candidates),
        is_behind=brake_behind,
    )


def _signal_rows(
    actions: Sequence[Action], holdings: Sequence[Holding]
) -> tuple[SignalRowView, ...]:
    names = {holding.ticker: holding for holding in holdings}
    rows = []
    for action in actions:
        holding = names[action.ticker]
        text = action_text(action)
        rows.append(
            SignalRowView(
                ticker=action.ticker,
                name=holding.name,
                href=f"/holdings/{action.ticker}",
                pct=entry_pct(holding),
                what=text.what.removeprefix(f"{action.ticker}："),
                next_step=text.next_step,
            )
        )
    return tuple(rows)


def _fetching(item: Undecided) -> bool:
    return item.signal.reason is WaitReason.FETCHING


def _waiting_text(board: SignalBoard) -> str | None:
    """新しい株価を待っている銘柄。朝はほとんどの銘柄がこれなので、1 文にまとめる。"""
    tickers = dict.fromkeys(item.ticker for item in board.undecided if _fetching(item))
    return f"新しい株価を待っています（{'・'.join(tickers)}）" if tickers else None


def _undecided_rows(snapshot: PortfolioSnapshot, board: SignalBoard) -> tuple[NoteRowView, ...]:
    holdings = {holding.ticker: holding for holding in snapshot.holdings}
    rows = []
    for item in board.undecided:
        if _fetching(item):
            continue
        holding = holdings[item.ticker]
        signals = holding.signals
        text = undecided_text(item, trade_date=None if signals is None else signals.trade_date)
        href = f"/holdings/{item.ticker}"
        if text.needs_edit and holding.instrument_id is not None:
            href = f"/holdings/{item.ticker}/input"
        rows.append(
            NoteRowView(item.ticker, text.text.removeprefix(f"{item.ticker}："), href, text.note)
        )
    return tuple(rows)


def _ask_row(scene: AskScene) -> NoteRowView:
    """場面の文と、その場面を済ませる画面。"""
    base = f"/holdings/{scene.ticker}"
    if scene.reason is AskReason.THESIS:
        return NoteRowView(scene.ticker, "仮説が、まだありません", f"{base}/thesis")
    text = "今の決算の解説が、まだありません"
    if scene.reason is AskReason.SIGNAL:
        names = "・".join(SIGNAL_KIND_LABEL[kind] for kind in scene.kinds)
        text = f"「{names}」の合図の解説が、まだありません"
        if len(text) > MAX_SENTENCE:
            text = "見直しの合図の解説が、まだありません"
    return NoteRowView(scene.ticker, text, f"{base}/prompt")


def _candidates_text(counts: CandidateCounts | None) -> str:
    if counts is None:
        return "候補のデータを読めません"
    return (
        f"条件達成 rotation {counts.rotation}・multibagger {counts.multibagger}"
        f"（{fmt.month_day(counts.trade_date)}）"
    )
