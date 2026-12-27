"""保有銘柄の 1 行（ホームと銘柄の一覧が使う）。

状態・区画は主役のゲージと同じ `src/domain/gauge.py` の値から出すので、ホーム・一覧・詳細で食い違わない。
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from src.analysis.segments import Segment
from src.domain.entry import holding_pct_from_entry
from src.domain.gauge import Cell, holding_gauge, strip_cells
from src.domain.labels import SIGNAL_KIND_LABEL, second_rotation_notice
from src.domain.signal_board import actions_for
from src.domain.types import Holding, PortfolioSnapshot, Settings
from src.view import format as fmt
from src.view.hero import GaugeView, gauge_view, state_mark
from src.view.industry import industry_lines


@dataclass(frozen=True)
class PctView:
    """% と向き。▲・▼ と色は `direction` から CSS とマクロが付ける。"""

    text: str
    direction: str  # up・down・flat・missing


@dataclass(frozen=True)
class StockRowView:
    ticker: str
    name: str
    href: str
    symbol: str
    word: str
    is_alert: bool
    signal_name: str | None  # いちばん上の合図の名前
    pct: PctView  # 買値比
    high_pct: PctView  # 高値比
    trade_date: date | None
    day_text: str  # いつの終値か
    gauge: GaugeView
    cells: tuple[Cell, ...]


def pct_view(value: Decimal | None) -> PctView:
    """向きは、表示の丸め（小数第 1 位）と同じ値で決める（「0.0%」に ▲ を付けない）。"""
    if value is None:
        return PctView("データ不足", "missing")
    rounded = value.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    direction = "up" if rounded > 0 else "down" if rounded < 0 else "flat"
    return PctView(fmt.signed_percent(value), direction)


def _high_pct(holding: Holding) -> Decimal | None:
    signals = holding.signals
    if signals is None or signals.close is None or signals.high is None or signals.high <= 0:
        return None
    return (signals.close / signals.high - 1) * 100


_SEGMENTS = tuple(Segment)


def ordered(holdings: Sequence[Holding], settings: Settings) -> tuple[Holding, ...]:
    """枠の順 → 合図のある銘柄 → 記号の順。"""

    def key(holding: Holding) -> tuple[int, bool, str]:
        symbol, _ = state_mark(holding, holding_gauge(holding, settings))
        return _SEGMENTS.index(holding.segment), symbol != "!", holding.ticker

    return tuple(sorted(holdings, key=key))


def holding_notes(snapshot: PortfolioSnapshot) -> tuple[str, ...]:
    """保有の全体への注意。同じ業種の重なりと、rotation が 2 つ以上あること。"""
    rotation = sum(1 for holding in snapshot.holdings if holding.segment is Segment.ROTATION)
    notice = second_rotation_notice(rotation) if rotation >= 2 else None
    return (*industry_lines(snapshot.same_industry), *(() if notice is None else (notice,)))


def entry_pct(holding: Holding) -> PctView:
    """買値比。"""
    return pct_view(holding_pct_from_entry(holding))


def stock_row(holding: Holding, settings: Settings, *, today: date) -> StockRowView:
    gauge = holding_gauge(holding, settings)
    symbol, word = state_mark(holding, gauge)
    is_alert = symbol == "!"
    actions = actions_for(holding) if is_alert else ()
    day = None if holding.signals is None else holding.signals.trade_date
    return StockRowView(
        ticker=holding.ticker,
        name=holding.name,
        href=f"/holdings/{holding.ticker}",
        symbol=symbol,
        word=word,
        is_alert=is_alert,
        signal_name=SIGNAL_KIND_LABEL[actions[0].event.kind] if actions else None,
        pct=entry_pct(holding),
        high_pct=pct_view(_high_pct(holding)),
        trade_date=day,
        day_text="株価待ち" if day is None else f"{fmt.day_label(day, today=today)}の終値",
        gauge=gauge_view(holding.ticker, gauge),
        cells=strip_cells(gauge),
    )
