"""市場の数字（設計 28 章）を、毎日の処理が取った日足から出す。DB には書かない。

式と丸めは `src/analysis/market_figures.py`。毎日の処理（`candidate_run`）だけが使う。
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.analysis.market_figures import (
    AVERAGE_BARS,
    SECTOR_SPANS,
    SECTOR_SYMBOLS,
    STOCK_BARS,
    WEEK,
    IndexPosition,
    MarketFigures,
    SectorStrength,
    breadth,
    index_over_average,
    relative_return,
)
from src.market.price_windows import window
from src.market.signal_inputs import SeriesBars, load_bars
from src.storage.models import Security


def _index_position(bars: SeriesBars, day: date, week_day: date) -> IndexPosition | None:
    now, week = window(bars, day, AVERAGE_BARS), window(bars, week_day, AVERAGE_BARS)
    if now is None or week is None:
        return None
    found = (index_over_average(now), index_over_average(week))
    return None if found[0] is None or found[1] is None else IndexPosition(found[0], found[1])


def _sector(symbol: str, bars: SeriesBars, day: date, index: SeriesBars) -> SectorStrength:
    """期間の始まりは S&P 500 の足で数える。業種の側にその日の足が無ければ、その期間だけ None。"""
    values: list[int | None] = []
    for span in SECTOR_SPANS:
        recent = window(index, day, span + 1)
        start = None if recent is None else bars.splits.get(recent[0][0])
        end = bars.splits.get(day)
        values.append(
            None
            if recent is None or start is None or end is None
            else relative_return(start, end, recent[0][1], recent[-1][1])
        )
    return SectorStrength(symbol, *values)


def market_figures(
    session: Session, run_id: int, day: date, index: SeriesBars, stocks: Iterable[SeriesBars]
) -> MarketFigures | None:
    """`day` は判定の日、`stocks` は株価を取った候補の足。S&P 500 の直近 6 本がそろわなければ None。"""
    recent = window(index, day, WEEK + 1)
    if recent is None:
        return None
    week_day = recent[0][0]
    pairs = []
    for bars in stocks:
        # 判定の日の足が無い銘柄と、誤りの足に当たった日は数えない（`window` は誤りの日を飛ばして前へ戻る）
        if day not in bars.splits or week_day not in bars.splits:
            continue
        now, week = window(bars, day, STOCK_BARS), window(bars, week_day, STOCK_BARS)
        if now is not None and week is not None:
            pairs.append((now, week))
    ids = {
        symbol: security_id
        for symbol, security_id in session.execute(
            select(Security.symbol, Security.id).where(Security.symbol.in_(SECTOR_SYMBOLS))
        )
    }
    return MarketFigures(
        week_date=week_day,
        index=_index_position(index, day, week_day),
        breadth=breadth(pairs),
        sectors=tuple(
            _sector(symbol, load_bars(session, run_id, ids[symbol]), day, index)
            if symbol in ids
            else SectorStrength(symbol, None, None, None)
            for symbol in SECTOR_SYMBOLS
        ),
    )
