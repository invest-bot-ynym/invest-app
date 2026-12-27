"""銘柄の一覧 `/holdings` の組み立て。形は `docs/design/2026-12-23-p4-gauge.md` の 3-3。

保有銘柄 1 つを 1 行にし、行ごとにその銘柄のゲージを描く。並びは、枠の順 → 合図のある順 → 記号の順に固定する
（持っているのは数銘柄で、見たいのは合図のある銘柄だから。並べ替えは無い）。
登録した候補は、その下に名前だけの行で置く。
"""

from dataclasses import dataclass
from itertools import groupby

from src.domain.clock import today_jst
from src.domain.labels import SEGMENT_LABEL
from src.domain.list_state import (
    ListState,
    SectionFill,
    candidates_fill,
    resolve_list_state,
)
from src.domain.types import Candidate, PortfolioSnapshot
from src.view.hero import HeroView, empty_hero, error_hero, loading_hero
from src.view.nav import FrameView, Tab
from src.view.stock_row import StockRowView, holding_notes, ordered, stock_row

_SCREEN = "保有銘柄"


@dataclass(frozen=True)
class RowGroupView:
    """枠 1 つぶん。`day_text` は、枠の中で日が同じときだけ見出しに出す（違えば行に出す）。"""

    label: str
    day_text: str | None
    rows: tuple[StockRowView, ...]


@dataclass(frozen=True)
class CandidateLineView:
    ticker: str
    name: str
    href: str
    segment: str


@dataclass(frozen=True)
class HoldingsView:
    state: ListState
    frame: FrameView
    is_sample: bool
    hero: HeroView | None = None  # 保有銘柄の行が無いときの主役
    groups: tuple[RowGroupView, ...] = ()
    notes: tuple[str, ...] = ()
    candidates: tuple[CandidateLineView, ...] = ()
    candidates_error: str | None = None
    error_items: tuple[str, ...] = ()


def _candidate_line(candidate: Candidate) -> CandidateLineView:
    return CandidateLineView(
        candidate.ticker,
        candidate.name,
        f"/holdings/{candidate.ticker}",
        SEGMENT_LABEL[candidate.planned_segment],
    )


def _groups(snapshot: PortfolioSnapshot) -> tuple[RowGroupView, ...]:
    today = snapshot.today or today_jst()
    groups = []
    holdings = ordered(snapshot.holdings, snapshot.settings)
    for segment, members in groupby(holdings, key=lambda holding: holding.segment):
        rows = tuple(stock_row(holding, snapshot.settings, today=today) for holding in members)
        days = {row.day_text for row in rows}
        shared = days.pop() if len(days) == 1 else None
        groups.append(RowGroupView(SEGMENT_LABEL[segment], shared, rows))
    return tuple(groups)


def build_holdings(snapshot: PortfolioSnapshot) -> HoldingsView:
    state = resolve_list_state(snapshot)
    count = len(snapshot.holdings)
    frame = FrameView(
        Tab.STOCKS,
        _SCREEN,
        end_text=f"{count} 銘柄" if state is ListState.NORMAL else None,
        has_hero=True,
    )
    if state is ListState.LOADING:
        return HoldingsView(state, frame, snapshot.is_sample, hero=loading_hero(_SCREEN))
    if state is ListState.ERROR:
        return HoldingsView(
            state,
            frame,
            snapshot.is_sample,
            hero=error_hero(_SCREEN),
            error_items=snapshot.error_unavailable_items,
        )
    unreadable = candidates_fill(snapshot) is SectionFill.UNREADABLE
    return HoldingsView(
        state,
        frame,
        snapshot.is_sample,
        hero=None if snapshot.holdings else empty_hero(_SCREEN),
        groups=_groups(snapshot),
        notes=holding_notes(snapshot),
        candidates=()
        if unreadable
        else tuple(
            _candidate_line(item) for item in sorted(snapshot.candidates, key=lambda c: c.ticker)
        ),
        candidates_error="登録した候補を読めませんでした" if unreadable else None,
    )
