"""「入力」のタブの、株の側（`/settings`）。形は docs/design/2026-12-25-p4-parts.md の 3-8。

銘柄に関する入力への入口だけを置く。線の値やデータの状態は、システムの側（`src/view/system.py`）。
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date

from src.domain.clock import today_jst
from src.domain.gauge import Cell
from src.domain.labels import SEGMENT_LABEL
from src.domain.list_state import ListState, resolve_list_state
from src.domain.types import InstrumentStatus, PortfolioSnapshot
from src.storage.input_facts import InputFacts
from src.storage.instruments_repo import StoredInstrument
from src.view.hero import MAX_CELLS, HeroLine, HeroView, count_gauge
from src.view.inputs import input_path, missing_inputs
from src.view.nav import FrameView, InputHalf, Tab, input_halves
from src.view.sections import ErrorCardView, LinkChipView, LinkView

TITLE = "入力"
_DELETED_TEXT = "削除しました"


@dataclass(frozen=True)
class InputStockView:
    """銘柄の 1 行。押すと、その銘柄の「入力」の画面へ。"""

    ticker: str
    name: str
    segment_text: str
    href: str
    missing: tuple[str, ...] = ()  # まだの欄


@dataclass(frozen=True)
class InputStocksView:
    holdings: tuple[InputStockView, ...]
    candidates: tuple[InputStockView, ...]
    holdings_empty_text: str | None
    candidates_empty_text: str | None


@dataclass(frozen=True)
class SettingsView:
    state: ListState
    frame: FrameView
    is_sample: bool
    halves: tuple[LinkChipView, ...]
    # テンプレートに基本状態の分岐をさせない（仕様 7-3 の踏襲）
    show_skeleton: bool = False
    hero: HeroView | None = None
    stocks: InputStocksView | None = None
    error: ErrorCardView | None = None
    saved_text: str | None = None


def _stock(stored: StoredInstrument, facts: InputFacts, today: date) -> InputStockView:
    label = SEGMENT_LABEL[stored.segment]
    if stored.status is InstrumentStatus.CANDIDATE:
        # まだ買っていない。確定した枠と見分ける（既存規則の踏襲）
        label = f"{label}（想定）"
    return InputStockView(
        ticker=stored.ticker,
        name=stored.name,
        segment_text=label,
        href=input_path(stored.ticker),
        missing=missing_inputs(stored, facts, today=today),
    )


def _stocks(
    instruments: Sequence[StoredInstrument], facts: Mapping[int, InputFacts], today: date
) -> InputStocksView:
    """銘柄は DB から（instruments 仕様 3-1）。"""
    rows = [
        (stored.status, _stock(stored, facts.get(stored.id, InputFacts()), today))
        for stored in instruments
    ]
    holdings = tuple(row for status, row in rows if status is InstrumentStatus.HOLDING)
    candidates = tuple(row for status, row in rows if status is InstrumentStatus.CANDIDATE)
    return InputStocksView(
        holdings=holdings,
        candidates=candidates,
        holdings_empty_text=None if holdings else "まだ保有銘柄がありません",
        candidates_empty_text=None if candidates else "登録した候補がありません",
    )


def _hero(stocks: InputStocksView) -> HeroView:
    """区画 1 つ＝保有銘柄 1 つ。まだの欄がある銘柄は曇り、そろった銘柄は光る。"""
    waiting = [stock for stock in stocks.holdings if stock.missing]
    link = None
    number = None
    lines: tuple[HeroLine, ...] = ()
    sentence: str | None
    if not stocks.holdings:
        word, sentence = "登録なし", "保有銘柄を登録すると、合図を判定します"
        link = LinkView("登録する", "/settings/instruments/new/holding")
    elif len(waiting) > 1:
        word, sentence, number = "入力待ち", None, str(len(waiting))
        lines = (HeroLine("・".join(stock.ticker for stock in waiting[:MAX_CELLS])),)
        link = LinkView("入力する", waiting[0].href)
    elif waiting:
        word, sentence = "入力待ち", f"{waiting[0].ticker} の{'・'.join(waiting[0].missing)}"
        link = LinkView("入力する", waiting[0].href)
    else:
        word, sentence = "入力済み", "入力はそろっています"
    return HeroView(
        view="close",
        title=f"入力　{word}",
        gauges=(
            count_gauge(
                [Cell.WAIT if stock.missing else Cell.CLEAR for stock in stocks.holdings],
                names=[stock.ticker for stock in stocks.holdings],
            ),
        ),
        symbol="－" if stocks.holdings and not waiting else "?",
        word=word,
        number=number,
        number_label=None if number is None else "銘柄",
        sentence=sentence,
        lines=lines,
        link=link,
        is_part=True,
    )


def build_settings(
    snapshot: PortfolioSnapshot,
    instruments: Sequence[StoredInstrument],
    *,
    facts: Mapping[int, InputFacts] | None = None,
    is_deleted: bool = False,
    today: date | None = None,
) -> SettingsView:
    """`facts` は、銘柄の id ごとの入力してある物（決算日と仮説）。"""
    state = resolve_list_state(snapshot)
    saved_text = _DELETED_TEXT if is_deleted else None
    halves = input_halves(InputHalf.STOCKS)

    if state is ListState.LOADING:
        return SettingsView(
            state,
            FrameView(Tab.SETTINGS, TITLE),
            snapshot.is_sample,
            halves,
            show_skeleton=True,
            saved_text=saved_text,
        )

    if state is ListState.ERROR:
        return SettingsView(
            state,
            FrameView(Tab.SETTINGS, TITLE),
            snapshot.is_sample,
            halves,
            saved_text=saved_text,
            error=ErrorCardView(
                message="データを取得できませんでした。",
                items=snapshot.error_unavailable_items,
                no_previous_note=None,
            ),
        )

    stocks = _stocks(instruments, facts or {}, today or today_jst())
    return SettingsView(
        state,
        FrameView(Tab.SETTINGS, TITLE, has_hero=True),
        snapshot.is_sample,
        halves,
        hero=_hero(stocks),
        stocks=stocks,
        saved_text=saved_text,
    )
