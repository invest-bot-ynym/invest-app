"""「市場」の画面（`/market`）と、AI に渡す市場の数字の文。

形は `docs/design/2026-12-25-p4-parts.md` の 3-10、数字の中身は `docs/specs/2026-12-20-analysis-rebuild-design.md` の 28 章。
DB もテンプレートも触らない純粋関数。どの数字も、候補の条件にも合図にも使っていない。
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from src.analysis.market_figures import (
    AVERAGE_BARS,
    STOCK_AVERAGE_BARS,
    Breadth,
    MarketFigures,
    SectorStrength,
)
from src.domain.labels import SECTOR_LABEL
from src.view import format as fmt
from src.view.nav import FrameView, Tab
from src.view.scale import PairRowView

PATH = "/market"
TITLE = "市場"
# 当てた一式に市場の数字が無い端末（前の形の一式・S&P 500 の日足が欠けた日の一式）と、一式をまだ読めていない端末（開いた直後など）
MISSING = ("市場の数字は、まだありません", "次の毎日の更新で、データがそろえば出ます")
NOT_LOADED = ("市場の数字を、まだ読めていません", "候補のデータを読めると、ここに出ます")
SECTOR_ORDER = "20 取引日の差で、強い順"
SECTOR_MISSING = "? は、株価のデータが足りない期間です"
SECTOR_NOTE = "強い業種が、次も強いとは限りません。過去の値動きで試すと、次の 20 取引日の業種選びには役立ちませんでした"
MARKET_HEAD = "投資ダッシュボードの市場の数字"
_NO_VALUE = "?"
_ABOVE_NAME = f"{STOCK_AVERAGE_BARS} 日平均超え"
_NEAR_NAME = "高値比 −10% 以内"

RULES: tuple[tuple[str, str], ...] = (
    ("S&P 500", f"ETF（SPY）の終値が、直近 {AVERAGE_BARS} 取引日の平均より何 % 上か下かです。1 週間前は、5 取引日前の値です"),
    (
        "市場の広がり",
        "候補を選ぶために株価を取った銘柄のうちの割合です。業績が伸びている会社が中心で、市場全体ではありません。"
        "高値は、直近 1 年の終値のいちばん高い値です",
    ),
    (
        "業種",
        "S&P 500 の会社を業種で 11 に分け、業種ごとの ETF の上昇率から、S&P 500 の上昇率を引いた差です。"
        "日数は取引日で、配当は含みません",
    ),
    ("使い道", "参考の表示です。候補の条件にも、売りの合図にも使っていません"),
)


@dataclass(frozen=True)
class SpreadView:
    name: str
    note: str
    rows: tuple[PairRowView, ...]  # 今・1 週間前


@dataclass(frozen=True)
class SectorRowView:
    name: str
    values: tuple[str, ...]  # 5 日・20 日・60 日


@dataclass(frozen=True)
class MarketPageView:
    frame: FrameView
    line: str
    next_text: str | None = None  # 数字が無いときの、次に起きること
    day_text: str | None = None
    index_text: str | None = None
    index_note: str | None = None
    spreads: tuple[SpreadView, ...] = ()
    spread_note: str | None = None
    # 20 日の差が大きい順。S&P 500 より強い業種と、そうでない業種（値が無いものは最後）
    stronger: tuple[SectorRowView, ...] = ()
    weaker: tuple[SectorRowView, ...] = ()
    copy_text: str = ""
    rules: tuple[tuple[str, str], ...] = RULES
    sector_order: str = SECTOR_ORDER
    sector_missing: str | None = None
    sector_note: str = SECTOR_NOTE


def tenths_percent(value: int | None) -> str:
    """0.1% 刻みの整数の、符号つきの文。"""
    if value is None:
        return _NO_VALUE
    sign = "" if value == 0 else fmt.MINUS if value < 0 else "+"
    return f"{sign}{abs(value) // 10}.{abs(value) % 10}%"


def _index_line(now: int) -> str:
    if now == 0:
        return f"S&P 500 は、{AVERAGE_BARS} 日平均と同じ高さです"
    return f"S&P 500 は、{AVERAGE_BARS} 日平均より{'上' if now > 0 else '下'}です"


def _spread(name: str, note: str, now: int, week: int) -> SpreadView:
    # 割合なので、棒の右の端は 100%
    return SpreadView(
        name,
        note,
        (
            PairRowView("今", f"{now}%", now, is_now=True),
            PairRowView("1 週間前", f"{week}%", week),
        ),
    )


def _spreads(found: Breadth) -> tuple[SpreadView, ...]:
    return (
        _spread(_ABOVE_NAME, "", found.above_average, found.above_average_week),
        _spread(_NEAR_NAME, "直近 1 年", found.near_high, found.near_high_week),
    )


def _by_strength(sectors: Sequence[SectorStrength]) -> list[SectorStrength]:
    return sorted(sectors, key=lambda item: (item.d20 is None, -(item.d20 or 0)))


def _row(item: SectorStrength) -> SectorRowView:
    return SectorRowView(
        SECTOR_LABEL[item.symbol], tuple(tenths_percent(value) for value in (item.d5, item.d20, item.d60))
    )


def market_text(trade_date: date, found: MarketFigures) -> str:
    """AI に渡す文。3 社の専用の設定を変えなくても使えるように、使い方もこの文の中に書く。"""
    lines = [f"{MARKET_HEAD}（{trade_date.isoformat()} の終値。かっこの中は {found.week_date.isoformat()}）"]
    if found.index is None:
        lines.append(f"S&P 500（SPY）の {AVERAGE_BARS} 日平均比: データ不足")
    else:
        lines.append(
            f"S&P 500（SPY）の {AVERAGE_BARS} 日平均比: "
            f"{tenths_percent(found.index.now)}（{tenths_percent(found.index.week)}）"
        )
    if found.breadth is None:
        lines.append("市場の広がり: データ不足")
    else:
        spread = found.breadth
        lines += [
            f"市場の広がり（候補を選ぶために株価を取った {spread.stocks} 銘柄のうち。市場全体ではない）:",
            f"・{STOCK_AVERAGE_BARS} 日平均より上の銘柄 {spread.above_average}%（{spread.above_average_week}%）",
            f"・1 年の高値から −10% 以内の銘柄 {spread.near_high}%（{spread.near_high_week}%）",
        ]
    lines.append("業種の ETF の上昇率から S&P 500 の上昇率を引いた差（単位は % ポイント。5・20・60 取引日。配当は含まない）:")
    for item in _by_strength(found.sectors):
        values = " / ".join(
            "データ不足" if value is None else tenths_percent(value) for value in (item.d5, item.d20, item.d60)
        )
        lines.append(f"・{SECTOR_LABEL[item.symbol]}（{item.symbol}） {values}")
    lines += [
        "使い方: この数字を正とし、自分で調べた数字と違うときは両方を書いてください。"
        "業種の強さは、次に上がる業種の予想ではありません。",
        "ETF への資金の出入りは、含めていません。調べて使うときは、出典と日付を書いてください。",
    ]
    return "\n".join(lines)


def build_market_page(
    current: tuple[date, MarketFigures] | None, *, today: date, is_loaded: bool = True
) -> MarketPageView:
    frame = FrameView(Tab.PICKS, TITLE, back_href="/screening")
    if current is None:
        line, next_text = MISSING if is_loaded else NOT_LOADED
        return MarketPageView(frame, line, next_text)
    trade_date, found = current
    ordered = _by_strength(found.sectors)
    year = "" if trade_date.year == today.year else f"{trade_date.year}年"
    index = found.index
    return MarketPageView(
        frame,
        "S&P 500 の位置は、データ不足です" if index is None else _index_line(index.now),
        day_text=f"{year}{fmt.month_day(trade_date)}の終値",
        index_text=None if index is None else tenths_percent(index.now),
        index_note=None if index is None else f"1 週間前 {tenths_percent(index.week)}",
        spreads=() if found.breadth is None else _spreads(found.breadth),
        spread_note=(
            "? データ不足" if found.breadth is None else f"候補を選ぶために株価を取った {found.breadth.stocks} 銘柄のうちの割合"
        ),
        stronger=tuple(_row(item) for item in ordered if item.d20 is not None and item.d20 > 0),
        weaker=tuple(_row(item) for item in ordered if item.d20 is None or item.d20 <= 0),
        sector_missing=(
            SECTOR_MISSING
            if any(None in (item.d5, item.d20, item.d60) for item in found.sectors)
            else None
        ),
        copy_text=market_text(trade_date, found),
    )
