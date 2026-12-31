"""値段の高さ（設計 30・31 章）を、長く取った日足と、DB の 1 株利益から出す。DB には書かない。

式と丸めは `src/analysis/valuation_position.py`。毎日の処理（`candidate_run`）は core の候補の上の 10 社、
端末は持っている core の銘柄（`held_valuation`）に使う。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from sqlalchemy.orm import Session

from src.analysis.valuation_position import WINDOW_DAYS, EpsStep, higher_than_share
from src.market import us_market_calendar
from src.market.facts_provider import DbFactsProvider
from src.market.financial_inputs import resolve_fye_month
from src.market.financial_trends import OneRead
from src.market.price_fetch import VALUATION_OUTPUTSIZE
from src.market.signal_inputs import SeriesBars, judged_bars, load_bars, load_run
from src.market.us_market_time import to_new_york
from src.scoring.eps_history import EpsKnown, eps_history


def _trading_day_on_or_before(day: date) -> date:
    return us_market_calendar.trading_days(day - timedelta(days=8), day)[-1]


def _step(known: EpsKnown, bars: SeriesBars) -> EpsStep:
    # 提出の日の比率だけを使う。足が欠けた日を前の日で代えると、間の分割を見落とす
    filed = _trading_day_on_or_before(to_new_york(known.filed).date())
    return EpsStep(
        known_on=to_new_york(known.accepted).date(),
        fiscal_end=known.fiscal_end,
        eps=known.value,
        split_ratio=bars.ratios.get(filed),
    )


def valuation_share(
    session: Session, *, cik: int, bars: SeriesBars, day: date, as_of: datetime
) -> int | None:
    """この 3 年のうち、PER が `day` より低かった日の割合（1 が 1%）。出せなければ None。"""
    provider = OneRead(DbFactsProvider(session, cik=cik))
    history = eps_history(
        provider, as_of=as_of, fye_month=resolve_fye_month(session, cik=cik, as_of=as_of)
    )
    past = us_market_calendar.trading_days(day - timedelta(days=WINDOW_DAYS * 2), day)[:-1]
    return higher_than_share(
        bars.splits,
        [_step(known, bars) for known in history],
        today=day,
        past_days=past[-WINDOW_DAYS:],
    )


def held_valuation(
    session: Session, ticker: str, *, cik: int | None, as_of: datetime
) -> tuple[date, int | None] | None:
    """持っている core の個別株の（株価の日, 割合）。端末の足が無ければ None、値を出せなければ割合が None。

    日は、画面と AI の本文のほかの数字と同じ、判定に使う足のいちばん新しい日。読む本数は毎日の処理と同じにする
    （買った日が古い保有は、もっと長い足がある）。
    """
    run = load_run(session)
    security_id = None if run is None else run.security_ids.get(ticker)
    if run is None or security_id is None:
        return None
    days = judged_bars(session, run, security_id).days
    if not days:
        return None
    if cik is None:
        return days[-1], None
    bars = load_bars(session, run.run_id, security_id, last=VALUATION_OUTPUTSIZE)
    return days[-1], valuation_share(session, cik=cik, bars=bars, day=days[-1], as_of=as_of)
