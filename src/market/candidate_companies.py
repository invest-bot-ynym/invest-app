"""株価の要らない条件がそろった会社（rotation・multibagger）。毎日の処理（Actions）だけが使う。

株価を取る銘柄の選び方（`price_fetch.load_targets`）と、候補の判定（`candidate_run`）が同じ一覧を使う。
条件の式は `src/analysis/candidates.py`。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from fractions import Fraction

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.analysis.candidates import (
    CompanyFigures,
    core_checks,
    core_rank,
    multibagger_checks,
    rank_key,
    rotation_company_checks,
)
from src.analysis.judgement import Verdict, all_of
from src.market.analysis_inputs import build_snapshot
from src.market.candidate_inputs import figures_from_row
from src.market.price_selection import PriceCandidate
from src.storage.models import CompanyMaterials, Security


@dataclass(frozen=True)
class CandidateCompany:
    symbol: str
    security_id: int
    cik: int
    figures: CompanyFigures
    fcf_ttm: Fraction | None  # multibagger だけが持つ（FCF 利回りの分子）


def _companies(session: Session) -> Iterator[CandidateCompany]:
    """適格で ETF でない銘柄と、その会社の材料（材料の行が無い会社は出さない）。"""
    rows = session.execute(
        select(Security.symbol, Security.id, CompanyMaterials)
        .join(CompanyMaterials, CompanyMaterials.cik == Security.cik)
        .where(Security.eligibility == "eligible", Security.is_etf.is_(False))
        .order_by(Security.symbol)
    ).all()
    for symbol, security_id, materials in rows:
        yield CandidateCompany(
            symbol=symbol,
            security_id=security_id,
            cik=materials.cik,
            figures=figures_from_row(materials),
            fcf_ttm=None,
        )


def rotation_companies(session: Session) -> tuple[CandidateCompany, ...]:
    """業績の質と業績の伸びがそろった会社。"""
    return tuple(
        c
        for c in _companies(session)
        if all_of(list(rotation_company_checks(c.figures).values())).verdict is Verdict.MET
    )


def multibagger_companies(session: Session, *, as_of: datetime) -> tuple[CandidateCompany, ...]:
    """FCF・株式数・資産と利益の伸びの差・売上の伸びがそろった会社。

    複数の種類の株を出している会社は、表紙の株数がどの株の分か決まらないので外す
    （`shares_outstanding.is_multi_class` と同じ数え方）。FCF は、ほかの 3 つがそろった会社だけ
    財務の一式から出す（1 社ずつ読むので、全社では時間がかかる）。
    """
    per_cik = Counter(
        session.scalars(
            select(Security.cik).where(
                Security.eligibility == "eligible", Security.cik.is_not(None)
            )
        )
    )
    found = []
    for company in _companies(session):
        checks = multibagger_checks(company.figures)
        others = [check for key, check in checks.items() if key != "fcf"]
        if per_cik[company.cik] >= 2 or all_of(others).verdict is not Verdict.MET:
            continue
        fcf = build_snapshot(session, cik=company.cik, as_of=as_of, is_etf=False).fcf_ttm
        figures = replace(company.figures, fcf_positive=None if fcf is None else fcf > 0)
        if multibagger_checks(figures)["fcf"].verdict is Verdict.MET:
            found.append(replace(company, figures=figures, fcf_ttm=fcf))
    return tuple(found)


def core_companies(session: Session) -> tuple[CandidateCompany, ...]:
    """core の条件がそろった会社を、候補の一覧と同じ並び（増配の年数・FCF で賄えているか）で。

    持っている銘柄と業種の違いは端末にしか無いので、ここでは見ない。
    """
    found = [
        c
        for c in _companies(session)
        if all_of(list(core_checks(c.figures).values())).verdict is Verdict.MET
    ]
    return tuple(sorted(found, key=lambda c: rank_key(c.symbol, *core_rank(c.figures))))


def rotation_order(companies: Sequence[CandidateCompany]) -> tuple[PriceCandidate, ...]:
    """株価を取る順に使う値（売上の伸び）を付ける。"""
    return tuple(
        PriceCandidate(c.symbol, c.security_id, c.figures.revenue_growth)
        for c in companies
        if c.figures.revenue_growth is not None
    )


def multibagger_order(companies: Sequence[CandidateCompany]) -> tuple[PriceCandidate, ...]:
    """株価を取る順に使う値（株式数の増減）を付ける。"""
    return tuple(
        PriceCandidate(c.symbol, c.security_id, c.figures.share_change)
        for c in companies
        if c.figures.share_change is not None
    )
