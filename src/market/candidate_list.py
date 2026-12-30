"""枠ごとの候補の一覧に出す値を集める（作り直し② C 部 Task 8。設計 3-4・5-3・6-3・7-2。DB には書かない）。

- core の候補は、公開データの `company_materials` に同じ条件の関数を当てて出す（株価が要らない）
- rotation と multibagger の候補は、毎日の処理が作った候補の一式（`candidate_sets`・`candidate_rows`）を読む
- 今の銘柄との比べ（rotation）は、候補の一式と端末の株価の、日・決まりの版・公開データの版がそろうときだけ
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from enum import StrEnum
from fractions import Fraction
from typing import Any
from weakref import WeakKeyDictionary

from sqlalchemy import Select, or_, select
from sqlalchemy.orm import Session

from src.analysis.candidates import (
    CANDIDATES_VERSION,
    CandidateState,
    CompanyFigures,
    PricePosition,
    candidate_state,
    core_checks,
    core_rank,
    multibagger_checks,
    rank_key,
    rank_value,
    rotation_company_checks,
)
from src.analysis.judgement import Check, Verdict
from src.analysis.price_materials import rebound_state
from src.analysis.segments import Segment
from src.domain.types import InstrumentStatus, SecurityKind
from src.market.price_windows import price_excess
from src.market.signal_inputs import (
    BENCHMARK_SYMBOL,
    COMPARE_SYMBOL,
    PriceRun,
    SeriesBars,
    load_bars,
    load_run,
)
from src.market.us_market_calendar import trading_days
from src.storage.candidate_passes_repo import StoredPass, last_passed_on, passes_for
from src.storage.candidates_repo import (
    StoredCandidate,
    StoredCandidateSet,
    current_set,
    qualified_counts,
)
from src.storage.earnings_dates_repo import latest_earnings_date
from src.storage.instruments_repo import StoredInstrument, list_instruments
from src.storage.models import ClosedTrade, CompanyMaterials, SecCompanyInfo, Security
from src.storage.positions_repo import latest_trade

# 推定の日のこの日数前より新しい提出があれば、その回はもう発表済みとみなす（計画の Task 3）
_ALREADY_REPORTED = timedelta(days=45)


class EarningsSource(StrEnum):
    ENTERED = "entered"
    ESTIMATED = "estimated"
    UNKNOWN = "unknown"


class EarningsReason(StrEnum):
    """買う前に確かめ直す理由（設計 5-3）。"""

    SOON = "soon"
    OVERDUE = "overdue"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Earnings:
    day: date | None
    source: EarningsSource
    reason: EarningsReason | None


@dataclass(frozen=True)
class CandidateItem:
    symbol: str
    name: str | None
    state: CandidateState
    rank: int | None  # 乗換は 1 が 1%、育成は 1 が 0.1%、core は増配の年数
    coverage: int | None  # core だけ。FCF ÷ 配当（1 が 0.1 倍）
    checks: Mapping[str, str]  # 条件の鍵 → met・unmet・unknown
    earnings: Earnings | None  # ETF は None
    passed_on: date | None
    linked: bool  # 今の公開データで、銘柄と会社の両方が合ったか
    new_industry: bool  # core だけ。持っている銘柄に無い業種
    is_etf: bool = False
    position: PricePosition = PricePosition()  # 株価の位置。core と、前の形の一式では空


@dataclass(frozen=True)
class HeldValue:
    symbol: str
    rank: int | None


class ComparisonState(StrEnum):
    READY = "ready"
    NO_HOLDING = "no_holding"
    NOT_ALIGNED = "not_aligned"  # 日か版がそろっていない


@dataclass(frozen=True)
class CandidateList:
    segment: Segment
    available: bool  # False なら候補の一式を読めていない（core は必ず True）
    trade_date: date | None
    qualified: tuple[CandidateItem, ...]
    qualified_total: int
    unknown: tuple[CandidateItem, ...]  # 株価を取った後に判定できなくなった銘柄
    unknown_companies: int  # 財務の値が足りず判定できない会社
    unknown_reasons: tuple[tuple[str, int], ...]  # 足りない値の名前と会社の数（多い順）
    comparison: ComparisonState | None = None  # 乗換だけ
    held: tuple[HeldValue, ...] = ()
    rebound: Check | None = None  # 乗換だけ


@dataclass(frozen=True)
class CandidateCounts:
    """候補の一式の、条件がそろった銘柄の数。"""

    trade_date: date
    rotation: int
    multibagger: int


# ---- 決算日 ----


def earnings_of(
    entered: date | None,
    estimate: date | None,
    last_filed: date | None,
    *,
    today: date,
    risk_days: int,
) -> Earnings:
    """次の決算日と、確かめ直す理由。入力した日（過ぎていないもの）→ 推定 → 分からない の順。"""
    if entered is not None and entered >= today:
        day, source = entered, EarningsSource.ENTERED
    elif estimate is not None:
        if estimate < today:
            reported = last_filed is not None and last_filed >= estimate - _ALREADY_REPORTED
            if reported:  # もう発表したのに、推定がまだ次へ進んでいない
                return Earnings(None, EarningsSource.UNKNOWN, EarningsReason.UNKNOWN)
            return Earnings(estimate, EarningsSource.ESTIMATED, EarningsReason.OVERDUE)
        day, source = estimate, EarningsSource.ESTIMATED
    else:
        return Earnings(None, EarningsSource.UNKNOWN, EarningsReason.UNKNOWN)
    soon = len(trading_days(today, day)) <= risk_days
    return Earnings(day, source, EarningsReason.SOON if soon else None)


def _entered_dates(
    session: Session, instruments: Sequence[StoredInstrument], symbols: Iterable[str]
) -> dict[str, date | None]:
    wanted = set(symbols)
    return {i.ticker: latest_earnings_date(session, i.id) for i in instruments if i.ticker in wanted}


def _estimates(session: Session, ciks: Iterable[int]) -> dict[int, tuple[date | None, date | None]]:
    rows = session.execute(
        select(
            CompanyMaterials.cik,
            CompanyMaterials.next_report_estimate,
            CompanyMaterials.last_report_filed,
        ).where(CompanyMaterials.cik.in_(set(ciks)))
    )
    return {cik: (estimate, filed) for cik, estimate, filed in rows}


# ---- 会社の材料 ----

_FIGURE_COLUMNS = (
    "gross_profit_to_assets",
    "share_change",
    "revenue_growth",
    "gross_profit_growth",
    "asset_profit_gap",
    "fcf_coverage",
)
# 枠ごとに条件が読む列。どれかが空の会社だけが「判定できない」になりうる
_READS = {
    Segment.ROTATION: _FIGURE_COLUMNS[:4],
    Segment.MULTIBAGGER: ("share_change", "revenue_growth", "asset_profit_gap"),
    Segment.CORE: ("fcf_coverage", "dividend_streak_years", "is_loss"),
}


def _figures(values: Mapping[str, Any], *, fcf_positive: bool | None) -> CompanyFigures:
    def ratio(name: str) -> Fraction | None:
        text = values.get(name)
        return None if text is None else Fraction(text)

    return CompanyFigures(
        **{name: ratio(name) for name in _FIGURE_COLUMNS},
        fcf_positive=fcf_positive,
        dividend_streak_years=values.get("dividend_streak_years"),
        is_loss=values.get("is_loss"),
    )


def _companies(segment: Segment, *columns: Any) -> Select[Any]:
    """適格で ETF でない銘柄の、`columns` とその枠の条件が読む列だけ（全社を読むので、行をモデルにしない）。"""
    return (
        select(*columns, *(getattr(CompanyMaterials, name) for name in _READS[segment]))
        .join(Security, Security.cik == CompanyMaterials.cik)
        .where(Security.eligibility == "eligible", Security.is_etf.is_(False))
    )


def _company_rows(session: Session, segment: Segment, *conditions: Any) -> list[Mapping[str, Any]]:
    query = _companies(segment, Security.symbol, Security.name, CompanyMaterials.cik)
    return [dict(row) for row in session.execute(query.where(*conditions)).mappings()]


UnknownCompanies = tuple[int, tuple[tuple[str, int], ...]]
# 端末の公開データの版ごとの、`_unknown_companies` の結果。元の表は、版を置き直すまで変わらない。
# 置き直すと共有エンジンが新しくなる（`market_entry.place_core`）ので、エンジンごとに持つ
_unknown_cache: WeakKeyDictionary[Any, dict[tuple[str, Segment], UnknownCompanies]] = WeakKeyDictionary()


def _unknown_companies(session: Session, segment: Segment, data_id: str | None) -> UnknownCompanies:
    """財務の条件で判定できない会社の数と、足りない値ごとの数（1 社が複数の値に数えられることがある）。

    全社を数えるので、端末では公開データの版ごとに 1 回だけ数える（`data_id` が None の PC では毎回数える）。
    """
    if data_id is None:
        return _count_unknown(session, segment)
    known = _unknown_cache.setdefault(session.get_bind(), {})
    if (data_id, segment) not in known:
        known[data_id, segment] = _count_unknown(session, segment)
    return known[data_id, segment]


def _count_unknown(session: Session, segment: Segment) -> UnknownCompanies:
    """育成の FCF は公開データに無いので数えない（財務のほかの条件だけで決める）。"""
    columns = [getattr(CompanyMaterials, name) for name in _READS[segment]]
    maybe = [column.is_(None) for column in columns]
    if segment is not Segment.CORE:
        maybe.append(CompanyMaterials.share_change.like("-%"))  # 減りすぎの株式数（`_shares`）
    reasons: Counter[str] = Counter()
    seen: set[int] = set()
    checks_of = {
        Segment.ROTATION: rotation_company_checks,
        Segment.MULTIBAGGER: multibagger_checks,
        Segment.CORE: core_checks,
    }[segment]
    # 値の組 → 足りない値の名前（判定できないのでなければ None）。同じ組（多くは全部が空）の会社が多い
    missing: dict[tuple[Any, ...], list[str] | None] = {}
    for cik, *values in session.execute(_companies(segment, CompanyMaterials.cik).where(or_(*maybe))):
        if cik in seen:
            continue
        key = tuple(values)
        if key not in missing:
            checks = checks_of(_figures(dict(zip(_READS[segment], values, strict=True)), fcf_positive=True))
            unknown = [set(c.reason.split("、")) for c in checks.values() if c.verdict is Verdict.UNKNOWN]
            is_unknown = candidate_state(checks) is CandidateState.UNKNOWN
            missing[key] = [name for names in unknown for name in names] if is_unknown else None
        names = missing[key]
        if names is None:
            continue
        seen.add(cik)
        reasons.update(names)
    return len(seen), tuple(sorted(reasons.items(), key=lambda item: (-item[1], item[0])))


# ---- core ----


def _industries(session: Session) -> dict[int, int]:
    """CIK → SIC の上 2 桁（分かる会社だけ）。"""
    rows = session.execute(select(SecCompanyInfo.cik, SecCompanyInfo.sic))
    return {cik: sic // 100 for cik, sic in rows if sic is not None}


def _held_industries(session: Session, held: Iterable[str], sic2: Mapping[int, int]) -> set[int]:
    ciks = session.scalars(select(Security.cik).where(Security.symbol.in_(set(held))))
    return {sic2[cik] for cik in ciks if cik is not None and cik in sic2}


def _core_list(
    session: Session,
    instruments: Sequence[StoredInstrument],
    held: set[str],
    *,
    limit: int,
    today: date,
    risk_days: int,
    data_id: str | None,
) -> CandidateList:
    sic2 = _industries(session)
    owned = _held_industries(session, held, sic2)
    found = []
    for row in _company_rows(session, Segment.CORE, CompanyMaterials.dividend_streak_years > 0):
        if row["symbol"] in held:
            continue
        figures = _figures(row, fcf_positive=None)
        checks = core_checks(figures)
        if candidate_state(checks) is CandidateState.QUALIFIED:
            industry = sic2.get(row["cik"])
            is_new = industry is not None and industry not in owned
            found.append((not is_new, rank_key(row["symbol"], *core_rank(figures)), row, figures, checks))
    found.sort(key=lambda item: item[:2])
    shown = found[:limit]
    symbols = [row["symbol"] for _, _, row, _, _ in shown]
    entered = _entered_dates(session, instruments, symbols)
    estimates = _estimates(session, [row["cik"] for _, _, row, _, _ in shown])
    passed = last_passed_on(session, Segment.CORE)
    items = []
    if COMPARE_SYMBOL not in held:
        name = session.scalar(select(Security.name).where(Security.symbol == COMPARE_SYMBOL))
        items.append(
            CandidateItem(
                symbol=COMPARE_SYMBOL,
                name=name,
                state=CandidateState.QUALIFIED,
                rank=None,
                coverage=None,
                checks={},
                earnings=None,
                passed_on=passed.get(COMPARE_SYMBOL),
                linked=True,
                new_industry=False,
                is_etf=True,
            )
        )
    for not_new, _, row, figures, checks in shown:
        years, coverage = core_rank(figures)
        items.append(
            CandidateItem(
                symbol=row["symbol"],
                name=row["name"],
                state=CandidateState.QUALIFIED,
                rank=years,
                coverage=coverage,
                checks={key: check.verdict.value for key, check in checks.items()},
                earnings=earnings_of(
                    entered.get(row["symbol"]),
                    *estimates.get(row["cik"], (None, None)),
                    today=today,
                    risk_days=risk_days,
                ),
                passed_on=passed.get(row["symbol"]),
                linked=True,
                new_industry=not not_new,
            )
        )
    unknown_count, reasons = _unknown_companies(session, Segment.CORE, data_id)
    return CandidateList(
        segment=Segment.CORE,
        available=True,
        trade_date=None,
        qualified=tuple(items),
        qualified_total=len(found),
        unknown=(),
        unknown_companies=unknown_count,
        unknown_reasons=reasons,
    )


# ---- rotation・multibagger ----


def _comparison(
    session: Session,
    run: PriceRun | None,
    current: StoredCandidateSet,
    symbols: Sequence[str],
    data_id: str | None,
    *,
    index: SeriesBars | None = None,
) -> tuple[ComparisonState, tuple[HeldValue, ...]]:
    """`index` は、呼ぶ側がもう読んだ `run` の SPY の足（無ければここで読む）。"""
    if not symbols:
        return ComparisonState.NO_HOLDING, ()
    if (
        run is None
        or run.latest != current.trade_date
        or current.rules_version != CANDIDATES_VERSION
        or (data_id is not None and current.base_data_id != data_id)
    ):
        return ComparisonState.NOT_ALIGNED, ()
    if index is None:
        index = load_bars(session, run.run_id, run.security_ids[BENCHMARK_SYMBOL])
    values = []
    for symbol in symbols:
        security_id = run.security_ids.get(symbol)
        excess = None
        if security_id is not None:
            excess = price_excess(load_bars(session, run.run_id, security_id), run.latest, index)
        values.append(HeldValue(symbol, rank_value(Segment.ROTATION, excess)))
    return ComparisonState.READY, tuple(values)


def _overlay_list(
    session: Session,
    segment: Segment,
    instruments: Sequence[StoredInstrument],
    held: set[str],
    *,
    limit: int,
    today: date,
    risk_days: int,
    data_id: str | None,
) -> CandidateList:
    unknown_count, reasons = _unknown_companies(session, segment, data_id)
    run = load_run(session) if segment is Segment.ROTATION else None
    rebound = None
    spy: SeriesBars | None = None
    if segment is Segment.ROTATION and run is not None:
        spy = load_bars(session, run.run_id, run.security_ids[BENCHMARK_SYMBOL])
        rebound = rebound_state([(day, spy.splits[day]) for day in spy.days])
    current = current_set(session)
    if current is None:
        return CandidateList(
            segment=segment,
            available=False,
            trade_date=None,
            qualified=(),
            qualified_total=0,
            unknown=(),
            unknown_companies=unknown_count,
            unknown_reasons=reasons,
            rebound=rebound,
        )
    rows = [r for r in current.rows if r.segment == segment.value and r.symbol not in held]
    rows.sort(key=lambda r: rank_key(r.symbol, r.rank_value))
    groups: dict[CandidateState, list[StoredCandidate]] = {state: [] for state in CandidateState}
    for row in rows:
        groups[CandidateState(row.state)].append(row)
    qualified = groups[CandidateState.QUALIFIED]
    # 上がりすぎ（急騰）の銘柄は一覧に出さない（2026-12-27 ynym）。銘柄の画面の条件には「上がりすぎ」と出る
    shown = [*qualified[:limit], *groups[CandidateState.UNKNOWN]]
    entered = _entered_dates(session, instruments, [row.symbol for row in shown])
    estimates = _estimates(session, [row.cik for row in shown])
    passed = last_passed_on(session, segment)

    def item(row: StoredCandidate) -> CandidateItem:
        linked = row.security_id is not None
        estimate, filed = estimates.get(row.cik, (None, None)) if linked else (None, None)
        return CandidateItem(
            symbol=row.symbol,
            name=row.name,
            state=CandidateState(row.state),
            rank=row.rank_value,
            coverage=None,
            checks=row.checks,
            earnings=earnings_of(
                entered.get(row.symbol) if linked else None,
                estimate,
                filed,
                today=today,
                risk_days=risk_days,
            ),
            passed_on=passed.get(row.symbol),
            linked=linked,
            new_industry=False,
            position=row.position,
        )

    comparison: ComparisonState | None = None
    values: tuple[HeldValue, ...] = ()
    if segment is Segment.ROTATION:
        mine = sorted(
            i.ticker
            for i in instruments
            if i.status is InstrumentStatus.HOLDING and i.segment is Segment.ROTATION
        )
        comparison, values = _comparison(session, run, current, mine, data_id, index=spy)
    return CandidateList(
        segment=segment,
        available=True,
        trade_date=current.trade_date,
        qualified=tuple(item(row) for row in qualified[:limit]),
        qualified_total=len(qualified),
        unknown=tuple(item(row) for row in groups[CandidateState.UNKNOWN]),
        unknown_companies=unknown_count,
        unknown_reasons=reasons,
        comparison=comparison,
        held=values,
        rebound=rebound,
    )


def candidate_counts(session: Session) -> CandidateCounts | None:
    """ホームに出す、条件がそろった候補の数（持っている銘柄を除く。`load_candidates` の `qualified_total` と同じ数）。

    足も会社の材料も読まない。候補の一式が無ければ None。
    """
    held = [i.ticker for i in list_instruments(session) if i.status is InstrumentStatus.HOLDING]
    found = qualified_counts(session, excluding=held)
    if found is None:
        return None
    trade_date, counts = found
    return CandidateCounts(
        trade_date=trade_date,
        rotation=counts.get(Segment.ROTATION.value, 0),
        multibagger=counts.get(Segment.MULTIBAGGER.value, 0),
    )


def load_candidates(
    session: Session,
    segment: Segment,
    *,
    limit: int,
    today: date,
    risk_days: int,
    data_id: str | None = None,
) -> CandidateList:
    """枠の候補の一覧。持っている銘柄（どの枠でも）は除く。

    `today` は米国東部の今日。`data_id` は端末が今使っている公開データの版（PC では None＝照らさない）。
    """
    instruments = list_instruments(session)
    held = {i.ticker for i in instruments if i.status is InstrumentStatus.HOLDING}
    if segment is Segment.CORE:
        return _core_list(
            session, instruments, held, limit=limit, today=today, risk_days=risk_days, data_id=data_id
        )
    return _overlay_list(
        session,
        segment,
        instruments,
        held,
        limit=limit,
        today=today,
        risk_days=risk_days,
        data_id=data_id,
    )


# ---- 1 銘柄（持っていない銘柄の画面と「見送った」） ----

# 株価の要る条件。候補の一式に無い銘柄では、端末で出さない
_PRICE_KEYS = frozenset({"strength", "not_overextended", "fcf"})


@dataclass(frozen=True)
class SegmentCandidate:
    """1 つの枠の条件の状態。`checks` に無い鍵は、候補の一式に入っていないので分からない条件。"""

    segment: Segment
    checks: Mapping[str, str]  # 条件の鍵 → met・unmet・unknown
    state: CandidateState | None  # 一式に無い乗換・育成と、候補の対象でない銘柄は None
    trade_date: date | None  # 一式の取引日（core と、一式に無い銘柄は None）
    rules_version: str  # 一式の行があっても決まりの版が古ければ、その版（株価の要る条件は出さない）
    rank: int | None = None  # 一式の並べる値（乗換は 1 が 1%、育成は 1 が 0.1%）
    position: PricePosition = PricePosition()  # 一式の株価の位置


@dataclass(frozen=True)
class CandidateDetail:
    ticker: str
    name: str
    is_etf: bool
    excluded: bool  # 銘柄の一覧にあるが、候補の対象でない（適格でない）
    cik: int | None
    segments: tuple[SegmentCandidate, ...]  # ETF は空
    earnings: Earnings | None  # ETF は None
    passes: tuple[StoredPass, ...]  # 新しい順
    trade: ClosedTrade | None  # いちばん新しい売った記録


def _verdicts(checks: Mapping[str, Check]) -> dict[str, str]:
    return {key: check.verdict.value for key, check in checks.items()}


def _segment_candidates(
    session: Session, symbol: str, cik: int | None, *, excluded: bool
) -> tuple[SegmentCandidate, ...]:
    materials = None if cik is None else session.get(CompanyMaterials, cik)
    names = (*_FIGURE_COLUMNS, "dividend_streak_years", "is_loss")
    values = {} if materials is None else {name: getattr(materials, name) for name in names}
    figures = _figures(values, fcf_positive=None)
    current = current_set(session)
    core = core_checks(figures)
    # 一覧（`_company_rows`）と同じく、適格でない銘柄は候補にしない
    core_state = None if excluded else candidate_state(core)
    found = [SegmentCandidate(Segment.CORE, _verdicts(core), core_state, None, CANDIDATES_VERSION)]
    company_checks = {
        Segment.ROTATION: rotation_company_checks,
        Segment.MULTIBAGGER: multibagger_checks,
    }
    for segment, checks_of in company_checks.items():
        rows = () if current is None else current.rows
        row = next(
            (
                r
                for r in rows
                if (r.segment, r.symbol, r.cik) == (segment.value, symbol, cik)
            ),
            None,
        )
        if current is not None and row is not None and current.rules_version == CANDIDATES_VERSION:
            found.append(
                SegmentCandidate(
                    segment,
                    row.checks,
                    None if excluded else CandidateState(row.state),
                    current.trade_date,
                    current.rules_version,
                    row.rank_value,
                    row.position,
                )
            )
            continue
        shown = {
            key: value
            for key, value in _verdicts(checks_of(figures)).items()
            if key not in _PRICE_KEYS
        }
        if current is not None and row is not None:
            # 前の版の決まりで決めた状態は使わない（今の基準の文と並ぶと、今の決まりで満たしたように読める）。
            # 並べる値（上昇率・利回り）と株価の位置は決まりに依らないので残す
            found.append(
                SegmentCandidate(
                    segment,
                    shown,
                    None,
                    current.trade_date,
                    current.rules_version,
                    row.rank_value,
                    row.position,
                )
            )
            continue
        found.append(SegmentCandidate(segment, shown, None, None, CANDIDATES_VERSION))
    return tuple(found)


def held_rotation_value(session: Session, symbol: str, *, data_id: str | None) -> int | None:
    """候補の一式に入っていない銘柄の、指数に対する上昇率（1 が 1%）を、端末の株価から出す。

    一覧の「今の銘柄との比べ」と同じ決まりで、株価の日・決まりの版・公開データの版が一式とそろうときだけ。
    そろわない・株価が足りないときは None。`data_id` は `load_candidates` と同じ。
    """
    current = current_set(session)
    if current is None:
        return None
    _, values = _comparison(session, load_run(session), current, [symbol], data_id)
    return values[0].rank if values else None


def load_candidate(
    session: Session, ticker: str, *, today: date, risk_days: int
) -> CandidateDetail | None:
    """持っていない 1 銘柄の値。銘柄の一覧（`securities`）にも登録にも無ければ None。

    一覧に無い登録済みの銘柄は、会社の値が無い形で返す。比べる先の ETF は、core の候補の一覧が
    必ず出すので、一覧に無くても返す。`today` は米国東部の今日。
    """
    security = session.scalars(select(Security).where(Security.symbol == ticker)).first()
    instrument = next((i for i in list_instruments(session) if i.ticker == ticker), None)
    if security is not None:
        name, cik, is_etf = security.name, security.cik, security.is_etf
    elif instrument is not None:
        name, cik, is_etf = instrument.name, None, False
    elif ticker == COMPARE_SYMBOL:
        name, cik, is_etf = "", None, True
    else:
        return None
    is_etf = is_etf or (instrument is not None and instrument.kind is SecurityKind.ETF)
    excluded = not is_etf and security is not None and security.eligibility != "eligible"
    earnings = None
    if not is_etf:
        entered = None if instrument is None else latest_earnings_date(session, instrument.id)
        estimate, filed = (None, None)
        if cik is not None:
            estimate, filed = _estimates(session, [cik]).get(cik, (None, None))
        earnings = earnings_of(entered, estimate, filed, today=today, risk_days=risk_days)
    return CandidateDetail(
        ticker=ticker,
        name=name,
        is_etf=is_etf,
        excluded=excluded,
        cik=cik,
        segments=() if is_etf else _segment_candidates(session, ticker, cik, excluded=excluded),
        earnings=earnings,
        passes=passes_for(session, ticker),
        trade=latest_trade(session, ticker),
    )
