"""「AI 解説」の入口 `/ask` の組み立て（作り直し④の部品の設計 3-6）。

主役は区画 1 つ＝保有している個別株 1 つ（今の決算について聞いた＝光る）。下は銘柄の行と、仮説が未設定の銘柄。
DB もテンプレートも触らない純粋関数。聞くとよい場面の決まりは `src/storage/ask_scenes.py` が持つ。
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from src.analysis.market_figures import MarketFigures
from src.domain.gauge import Cell
from src.domain.labels import SEGMENT_LABEL
from src.market.candidate_list import CandidateList
from src.storage.analysis_repo import StoredPrompt
from src.storage.ask_scenes import AskReason, AskScene
from src.view import format as fmt
from src.view.hero import MAX_CELLS, HeroLine, HeroView, count_gauge
from src.view.market_page import market_text
from src.view.nav import ASK_LABEL, FrameView, Tab
from src.view.screening import (
    TOP_COUNT,
    first_linked,
    has_top,
    is_all_top,
    linked_symbols,
)

TITLE = ASK_LABEL
NO_STOCK_TEXT = "解説を頼める銘柄がありません"
ETF_TEXT = "ETF は、AI 解説の対象外です"
ERROR_TEXT = "データを読めませんでした"
MAX_NAMES = 3
CANDIDATES_HEAD = "投資ダッシュボードの候補（条件がそろった銘柄。買いの合図ではない）"


@dataclass(frozen=True)
class AskStock:
    """保有している個別株 1 つの、聞いた記録。"""

    ticker: str
    name: str
    period_end: date | None  # 今の決算期末
    answered: tuple[StoredPrompt, ...]  # 回答が 1 件以上ある本文
    needs_thesis: bool  # multibagger なのに仮説が未設定


@dataclass(frozen=True)
class AskRowView:
    ticker: str
    name: str
    href: str
    is_asked: bool
    line: str


@dataclass(frozen=True)
class AskPageView:
    frame: FrameView
    hero: HeroView
    rows: tuple[AskRowView, ...]
    thesis_rows: tuple[AskRowView, ...]
    etf_text: str | None
    empty: bool  # 聞ける銘柄が無い
    candidates_text: str  # 「候補をまとめてコピーする」で写る文。読めない・上位 10 と同じなら空
    candidates_line: str  # そのボタンの 2 行目
    top_text: str = ""  # 「上位 10 銘柄ずつコピーする」で写る文。どの枠も 10 に足りなければ空
    top_line: str = ""
    register_href: str = "/settings/instruments/new/holding"


def candidates_text(lists: Sequence[CandidateList], *, top: int | None = None) -> str:
    """3 つの枠の候補を、1 回で AI に渡す文。1 行に 1 つの枠で、銘柄はティッカーだけ。`top` は、枠ごとに一覧の上から写す数。

    ⚠ 1 行目の頭は、3 社の専用の設定（`docs/ai/common-policy.md`）が見分ける目印。変えるときは両方を直す。
    """
    lines = [CANDIDATES_HEAD]
    for found in lists:
        shown = found.qualified if top is None else first_linked(found.qualified, top)
        symbols = linked_symbols(shown)
        # 上位の数で切ったときは、写す会社の数を書く（除いた行を足すと、10 社なのに「上から 11」になる）
        listed = len(symbols) if len(symbols) == top else sum(1 for item in shown if not item.is_etf)
        notes = [] if found.trade_date is None else [f"{found.trade_date.isoformat()} の終値"]
        if found.qualified_total > listed:
            notes.append(f"{found.qualified_total} 銘柄のうち上から {listed}")
        # 除いたことを書かないと、「なし」や少ない数を、候補がそれだけだと読める
        if len(symbols) < len(shown):
            notes.append(f"対応を確かめられない {len(shown) - len(symbols)} 銘柄は除く")
        head = SEGMENT_LABEL[found.segment] + (f"（{'・'.join(notes)}）" if notes else "")
        if not found.available:
            lines.append(f"{head}: データを読めない")
        else:
            lines.append(f"{head}: {', '.join(symbols) or 'なし'}")
    return "\n".join(lines)


def _is_asked(stock: AskStock) -> bool:
    """今の決算（決算期末が分からなければ、いつでも）について聞いたか。"""
    if stock.period_end is None:
        return bool(stock.answered)
    return any(prompt.basis_period_end == stock.period_end for prompt in stock.answered)


def _line(stock: AskStock, scene: AskScene | None, today: date) -> str:
    if scene is not None and scene.reason is AskReason.SIGNAL:
        return "見直しの合図の解説が、まだありません"
    if _is_asked(stock):
        latest = max(prompt.basis_date for prompt in stock.answered)
        year = "" if latest.year == today.year else f"{latest.year}年"
        return f"{year}{fmt.month_day(latest)}の解説があります"
    return "前の決算の解説のままです" if stock.answered else "解説が、まだありません"


def _hero(stocks: Sequence[AskStock]) -> HeroView:
    head = TITLE
    if not stocks:
        return HeroView(
            view="close",
            title=f"{head}　{NO_STOCK_TEXT}",
            gauges=(count_gauge((Cell.OFF,)),),
            symbol="－",
            word="銘柄なし",
            sentence=NO_STOCK_TEXT,
            is_part=True,
        )
    cells = tuple(Cell.CLEAR if _is_asked(stock) else Cell.OFF for stock in stocks)
    names = tuple(stock.ticker for stock in stocks) if len(stocks) <= MAX_NAMES else ()
    left = [stock.ticker for stock in stocks if not _is_asked(stock)]
    word = "解説待ち" if left else "解説済み"
    number, label, sentence = None, None, None
    lines: tuple[HeroLine, ...] = ()
    if len(left) == 1:
        number, label = left[0], "今の決算"
    elif left:
        number, label = str(len(left)), "銘柄"
        lines = (HeroLine("・".join(left[:MAX_CELLS])),)
    else:
        sentence = "今の決算の解説は、そろっています"
    return HeroView(
        view="close",
        title=f"{head}　{word}",
        gauges=(count_gauge(cells, names=names),),
        symbol="?" if left else "－",
        word=word,
        number=number,
        number_label=label,
        sentence=sentence,
        lines=lines,
        is_part=True,
    )


def build_ask_page(
    stocks: Sequence[AskStock],
    scenes: Sequence[AskScene],
    *,
    today: date,
    candidates: Sequence[CandidateList] = (),
    market: tuple[date, MarketFigures] | None = None,
    has_etf: bool = False,
    failed: bool = False,
) -> AskPageView:
    """`stocks` は ticker の順。場面のある銘柄を、場面の順で先に並べる。"""
    scene_of = {scene.ticker: scene for scene in scenes}
    order = {scene.ticker: index for index, scene in enumerate(scenes)}
    ordered = sorted(stocks, key=lambda s: (order.get(s.ticker, len(order)), s.ticker))
    rows = tuple(
        AskRowView(
            stock.ticker,
            stock.name,
            f"/holdings/{stock.ticker}/prompt",
            _is_asked(stock),
            _line(stock, scene_of.get(stock.ticker), today),
        )
        for stock in ordered
    )
    thesis_rows = tuple(
        AskRowView(
            stock.ticker,
            stock.name,
            f"/holdings/{stock.ticker}/thesis",
            False,
            "何が伸びるかを、まだ決めていません",
        )
        for stock in ordered
        if stock.needs_thesis
    )
    hero = _hero(ordered)
    if failed:
        hero = HeroView(
            view="close",
            title=f"{TITLE}　{ERROR_TEXT}",
            gauges=(count_gauge((Cell.WAIT,)),),
            symbol="?",
            word="データなし",
            sentence=ERROR_TEXT,
            is_part=True,
        )
    tail = "" if market is None else f"\n\n{market_text(*market)}"
    copied = f"{candidates_text(candidates)}{tail}" if candidates else ""
    top_copied = ""
    if any(has_top(found.qualified) for found in candidates):
        top_copied = f"{candidates_text(candidates, top=TOP_COUNT)}{tail}"
        if all(is_all_top(found.qualified) for found in candidates):
            copied = ""
    return AskPageView(
        frame=FrameView(Tab.ASK, TITLE, has_hero=True),
        hero=hero,
        rows=rows,
        thesis_rows=thesis_rows,
        etf_text=ETF_TEXT if has_etf else None,
        empty=not rows and not failed,
        candidates_text=copied,
        candidates_line="3 つの枠の一覧を全部写します"
        if market is None
        else "一覧の全部と、市場の数字を写します",
        top_text=top_copied,
        top_line="3 つの枠を 1 回で写します"
        if market is None
        else "3 つの枠と、市場の数字を写します",
    )
