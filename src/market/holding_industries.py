"""持っている銘柄の業種の偏り（設計 8 章）を、DB から数える。DB には書かない。"""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.analysis.concentration import Group, same_industry
from src.domain.types import InstrumentStatus, SecurityKind
from src.storage.instruments_repo import StoredInstrument
from src.storage.models import SecCompanyInfo, Security


def held_groups(session: Session, instruments: Sequence[StoredInstrument]) -> tuple[Group, ...]:
    """持っている銘柄を、業種（SIC の上 2 桁）ごとに数える。ETF は数えない。問い合わせは 2 回まで。"""
    held = {
        i.ticker
        for i in instruments
        if i.status is InstrumentStatus.HOLDING and i.kind is not SecurityKind.ETF
    }
    if not held:
        return ()
    ciks = {
        symbol: cik
        for symbol, cik, is_etf in session.execute(
            select(Security.symbol, Security.cik, Security.is_etf).where(Security.symbol.in_(held))
        )
        if not is_etf and cik is not None
    }
    sics: dict[int, int | None] = {
        cik: sic
        for cik, sic in session.execute(
            select(SecCompanyInfo.cik, SecCompanyInfo.sic).where(SecCompanyInfo.cik.in_(set(ciks.values())))
        )
    }
    by_symbol: dict[str, int | None] = {}
    for symbol, cik in ciks.items():
        sic = sics.get(cik)
        by_symbol[symbol] = None if sic is None else sic // 100
    return same_industry(by_symbol)
