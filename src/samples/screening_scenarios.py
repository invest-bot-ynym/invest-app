"""候補の画面のダミーシナリオ 3 種（`normal`・`empty`・`unavailable`）。値と銘柄はすべて架空。"""

from dataclasses import replace
from datetime import date

from src.analysis.candidates import CandidateState
from src.analysis.judgement import Check, Verdict
from src.analysis.segments import Segment
from src.market.candidate_list import (
    CandidateItem,
    CandidateList,
    ComparisonState,
    Earnings,
    EarningsReason,
    EarningsSource,
    HeldValue,
)

_TRADE_DATE = date(2026, 12, 1)

_CHECKS: dict[Segment, dict[str, str]] = {
    Segment.CORE: dict.fromkeys(("streak", "no_loss", "covered"), "met"),
    Segment.ROTATION: dict.fromkeys(("quality", "growth", "strength", "not_overextended"), "met"),
    Segment.MULTIBAGGER: dict.fromkeys(("fcf", "shares", "gap", "revenue"), "met"),
}


def _item(segment: Segment, symbol: str, name: str, rank: int | None, **changes: object) -> CandidateItem:
    item = CandidateItem(
        symbol=symbol,
        name=name,
        state=CandidateState.QUALIFIED,
        rank=rank,
        coverage=13 if segment is Segment.CORE else None,
        checks=_CHECKS[segment],
        earnings=Earnings(date(2027, 2, 3), EarningsSource.ESTIMATED, None),
        passed_on=None,
        linked=True,
        new_industry=segment is Segment.CORE,
    )
    return replace(item, **changes)  # type: ignore[arg-type]


def _normal(segment: Segment) -> CandidateList:
    rank = 12 if segment is not Segment.MULTIBAGGER else 45
    soon = Earnings(date(2026, 12, 4), EarningsSource.ENTERED, EarningsReason.SOON)
    rows = [
        _item(segment, "SMPA", "Sample Pharma Inc.", rank),
        _item(segment, "ACME", "ACME Robotics Inc.", rank - 3, earnings=soon, passed_on=date(2026, 11, 30)),
    ]
    total = len(rows)
    if segment is Segment.CORE:
        rows.insert(
            0,
            _item(
                segment, "SMPE", "Sample Total Market ETF", None,
                coverage=None, checks={}, earnings=None, new_industry=False, is_etf=True,
            ),  # fmt: skip
        )
    over: tuple[CandidateItem, ...] = ()
    unknown: tuple[CandidateItem, ...] = ()
    if segment is Segment.ROTATION:
        checks = {**_CHECKS[segment], "not_overextended": "unmet"}
        over = (
            _item(
                segment, "SMPS", "Sample Semiconductor Inc.", 35,
                state=CandidateState.OVEREXTENDED, checks=checks,
            ),  # fmt: skip
        )
    if segment is not Segment.CORE:
        missing = {**_CHECKS[segment], "price": "unknown"}
        unknown = (
            _item(
                segment, "SMPE", "Sample Total Market ETF", None,
                state=CandidateState.UNKNOWN, checks=missing, linked=False,
            ),  # fmt: skip
        )
    return CandidateList(
        segment=segment,
        available=True,
        trade_date=None if segment is Segment.CORE else _TRADE_DATE,
        qualified=tuple(rows),
        qualified_total=total,
        overextended=over,
        unknown=unknown,
        unknown_companies=2630,
        unknown_reasons=(("粗利益の伸び", 2630), ("株式数の増減", 41)),
        comparison=ComparisonState.READY if segment is Segment.ROTATION else None,
        held=(HeldValue("SMPS", 8),) if segment is Segment.ROTATION else (),
        rebound=Check(Verdict.MET) if segment is Segment.ROTATION else None,
    )


def _empty(segment: Segment) -> CandidateList:
    return CandidateList(
        segment=segment,
        available=True,
        trade_date=None if segment is Segment.CORE else _TRADE_DATE,
        qualified=(),
        qualified_total=0,
        overextended=(),
        unknown=(),
        unknown_companies=0,
        unknown_reasons=(),
        comparison=ComparisonState.NO_HOLDING if segment is Segment.ROTATION else None,
    )


def _unavailable(segment: Segment) -> CandidateList:
    return replace(_empty(segment), available=False, trade_date=None, comparison=None)


_SCENARIOS = {"normal": _normal, "empty": _empty, "unavailable": _unavailable}

SCREENING_SCENARIO_NAMES: tuple[str, ...] = tuple(_SCENARIOS)


def get_screening_scenario(name: str, segment: Segment) -> CandidateList:
    """未知の name は KeyError（ルートが 404 に変換する）。"""
    return _SCENARIOS[name](segment)
