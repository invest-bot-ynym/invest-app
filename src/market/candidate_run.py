"""次に買う候補の判定（作り直し② C 部 Task 5）。毎日の処理（Actions）だけが使う。DB には書かない。

会社の一覧は `candidate_companies`、株価の材料は `price_windows`、条件の式は
`src/analysis/candidates.py`、行の形は `candidate_overlay`。判定の日は、指数の最新の足の日。
"""

from __future__ import annotations

import json
from collections.abc import Container, Sequence
from dataclasses import replace
from datetime import date, timedelta
from fractions import Fraction

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.analysis.candidates import (
    CandidateState,
    candidate_state,
    multibagger_checks,
    price_position,
    rank_key,
    rank_value,
    rotation_company_checks,
    rotation_price_checks,
)
from src.analysis.followup import BREAKOUT_BARS, Group, rotation_extras
from src.analysis.industry import industry_strength
from src.analysis.judgement import Check, Verdict, ratio
from src.analysis.price_materials import market_cap, to_eval_basis
from src.analysis.segments import Segment
from src.market import us_market_calendar
from src.market.candidate_companies import (
    CandidateCompany,
    core_companies,
    multibagger_companies,
    multibagger_order,
    rotation_companies,
    rotation_order,
)
from src.market.candidate_overlay import (
    PRICE_CHECK,
    CandidateRow,
    CandidateSet,
    ValuationRow,
)
from src.market.market_run import market_figures
from src.market.price_selection import BENCHMARK_SYMBOL, CORE_CAP, select_price_targets
from src.market.price_windows import price_materials, window
from src.market.shares_outstanding import SharesAvailable, shares_outstanding_at
from src.market.signal_inputs import SeriesBars, load_bars
from src.market.valuation_run import valuation_share
from src.storage.models import (
    PriceBar,
    PriceFetchRun,
    PriceSelection,
    SecCompanyInfo,
    Security,
)

_SEGMENT_ORDER = (Segment.ROTATION.value, Segment.MULTIBAGGER.value)


def _latest_run(session: Session) -> PriceFetchRun:
    """最新の価格 run。完了していなければ ValueError（古い run で代用しない）。"""
    run = session.scalar(select(PriceFetchRun).order_by(PriceFetchRun.id.desc()).limit(1))
    if run is None or run.status != "completed":
        raise ValueError("最新の価格 run が完了していません（先に prices を実行してください）")
    return run


def failed_candidates(session: Session) -> tuple[int, int]:
    """最新の価格 run で取りに行った候補（`selected` と `fetch_failed`）の `(失敗, 全体)`。

    取りに行っていない候補（`excluded_by_cap`・`not_updated`）は数えない。
    """
    rows = session.execute(
        select(PriceSelection.status, func.count())
        .where(
            PriceSelection.price_run_id == _latest_run(session).id,
            PriceSelection.basis == "candidate",
            PriceSelection.status.in_(("selected", "fetch_failed")),
        )
        .group_by(PriceSelection.status)
    ).all()
    counts = {status: count for status, count in rows}
    failed = counts.get("fetch_failed", 0)
    return failed, failed + counts.get("selected", 0)


def _index(session: Session, run_id: int) -> tuple[date, SeriesBars]:
    """(判定の日, 指数の足)。判定の日は、指数の分割調整の足がある最新の取引日。"""
    spy_id = session.scalar(select(Security.id).where(Security.symbol == BENCHMARK_SYMBOL))
    days = session.scalars(
        select(PriceBar.bar_date).where(
            PriceBar.price_run_id == run_id,
            PriceBar.security_id == spy_id,
            PriceBar.adjustment_mode == "splits",
            PriceBar.close_micros > 0,
        )
    )
    latest = max((d for d in days if us_market_calendar.is_trading_day(d)), default=None)
    if spy_id is None or latest is None:
        raise ValueError(f"価格 run に {BENCHMARK_SYMBOL} の日足がありません")
    return latest, load_bars(session, run_id, spy_id)


def _fcf_yield(
    session: Session, company: CandidateCompany, bars: SeriesBars, day: date
) -> Fraction | None:
    """FCF ÷ 時価総額。時価総額は、表紙の株数と判定の日の調整なしの終値から出す。"""
    shares = shares_outstanding_at(session, company.cik, price_as_of=day)
    if not isinstance(shares, SharesAvailable):
        return None
    close = bars.raw.get(day)
    ratio_now = bars.ratios.get(day)
    # 株数の日（休みの日なら直前の取引日）の比率だけを使う。欠けた日を前の日で代えると、間の分割を見落とす
    shares_day = us_market_calendar.trading_days(shares.end - timedelta(days=8), shares.end)[-1]
    ratio_then = bars.ratios.get(shares_day)
    if close is None or ratio_now is None or ratio_then is None:
        return None
    # 終値を株数の日の基準に直してから掛ける（その後の分割で時価総額が変わらない）
    close_then = to_eval_basis(close, ratio_at_value=ratio_now, ratio_at_eval=ratio_then)
    return ratio(company.fcf_ttm, market_cap(close_then, Fraction(shares.val)))


def _sic2(session: Session, companies: Sequence[CandidateCompany]) -> dict[str, int | None]:
    """銘柄 → SIC の上 2 桁（分からなければ None）。"""
    sic_by_cik: dict[int, int | None] = {
        cik: sic
        for cik, sic in session.execute(
            select(SecCompanyInfo.cik, SecCompanyInfo.sic).where(
                SecCompanyInfo.cik.in_([c.cik for c in companies])
            )
        )
    }
    result: dict[str, int | None] = {}
    for company in companies:
        sic = sic_by_cik.get(company.cik)
        result[company.symbol] = None if sic is None else sic // 100
    return result


def _judged_targets(
    rotation: Sequence[CandidateCompany], multibagger: Sequence[CandidateCompany]
) -> set[tuple[str, str]]:
    """乗換と育成の候補として取る系列（銘柄, 調整方式）。取るときと同じ選び方で出し直す。"""
    items = select_price_targets(
        rotation_order(rotation), multibagger_order(multibagger), benchmark_security_id=0
    )
    return {(item.symbol, mode) for item in items if item.status == "selected" for mode in item.modes}


def _benchmark_symbols(session: Session, run_id: int) -> frozenset[str]:
    """比べる相手と、答え合わせのためだけに取った銘柄。"""
    return frozenset(
        session.scalars(
            select(PriceSelection.symbol).where(
                PriceSelection.price_run_id == run_id, PriceSelection.basis == "benchmark"
            )
        )
    )


def _valuation(
    session: Session, run: PriceFetchRun, fetched: Container[tuple[str, str]], day: date
) -> tuple[ValuationRow, ...]:
    """core の上の会社の、値段の高さ（設計 30 章）。出せない会社の行は入れない。"""
    rows = []
    for company in core_companies(session)[:CORE_CAP]:
        if (company.symbol, "none") not in fetched:
            continue
        bars = load_bars(session, run.id, company.security_id)
        share = valuation_share(session, cik=company.cik, bars=bars, day=day, as_of=run.started_at)
        if share is not None:
            rows.append(ValuationRow(company.symbol, company.cik, share))
    return tuple(rows)


def judge_candidates(session: Session) -> CandidateSet:
    """この run で株価を取った銘柄を、枠ごとに判定する。見送り（rejected）の行は入れない。

    市場の数字と、core の値段の高さも添える。

    最新の価格 run が完了していない・指数の足が無いと ValueError。
    """
    run = _latest_run(session)
    day, index_bars = _index(session, run.id)

    fetched = {(symbol, mode) for symbol, mode in json.loads(run.targets_json)}
    rotation_all = rotation_companies(session)
    multibagger_all = multibagger_companies(session, as_of=run.started_at)
    # 値段の高さのためだけに取った core の会社を、乗換・育成の候補に入れない（枠の上限で外れた会社が混ざる）
    targets = fetched & _judged_targets(rotation_all, multibagger_all)
    # 答え合わせの結果のためだけに取った会社も同じ（枠で外れた候補を、`price_fetch.add_followups` が足している）
    not_judged = _benchmark_symbols(session, run.id)
    targets = {(symbol, mode) for symbol, mode in targets if symbol not in not_judged}
    rotation = [c for c in rotation_all if (c.symbol, "splits") in targets]
    multibagger = [c for c in multibagger_all if (c.symbol, "none") in targets]

    companies = {c.symbol: c for c in (*rotation, *multibagger)}
    # 長く取った銘柄も、判定には新しい `outputsize` 本だけを使う（古い足で、飛びの見分けの結果が変わらないように）
    bars = {
        s: load_bars(session, run.id, c.security_id, last=run.outputsize)
        for s, c in companies.items()
    }
    materials = {s: price_materials(bars[s], day, index_bars) for s in companies}
    sic2 = _sic2(session, tuple(companies.values()))
    excess = {s: m.excess for s, m in materials.items()}

    judged = [
        *((Segment.ROTATION, c) for c in rotation),
        *((Segment.MULTIBAGGER, c) for c in multibagger),
    ]
    rows = []
    extras: dict[str, frozenset[Group]] = {}
    for segment, company in judged:
        symbol = company.symbol
        usable = day in bars[symbol].splits
        if segment is Segment.ROTATION:
            value = materials[symbol].excess
            checks = {
                **rotation_company_checks(company.figures),
                **rotation_price_checks(
                    distance=materials[symbol].distance,
                    excess=value,
                    industry=industry_strength(symbol, sic2, excess) if usable else None,
                    overextension=materials[symbol].over,
                    surge=materials[symbol].surge,
                    rise=materials[symbol].rise,
                ),
            }
        else:
            value = _fcf_yield(session, company, bars[symbol], day)
            positive = None if value is None else value > 0
            checks = multibagger_checks(replace(company.figures, fcf_positive=positive))
        if not usable:
            checks[PRICE_CHECK] = Check(Verdict.UNKNOWN, "株価")
            value = None
        state = candidate_state(checks)
        if state is CandidateState.REJECTED:
            continue
        if segment is Segment.ROTATION and state is CandidateState.QUALIFIED:
            recent = window(bars[symbol], day, BREAKOUT_BARS)
            extras[symbol] = rotation_extras(
                [close for _, close in recent or ()], company.figures.revenue_growth
            )
        rows.append(
            CandidateRow(
                symbol=symbol,
                cik=company.cik,
                segment=segment.value,
                state=state.value,
                rank_value=rank_value(segment, value),
                checks={key: check.verdict.value for key, check in checks.items()},
                position=price_position(
                    distance=materials[symbol].distance,
                    rise=materials[symbol].rise,
                    move=materials[symbol].move,
                ),
            )
        )
    rows.sort(key=lambda r: (_SEGMENT_ORDER.index(r.segment), rank_key(r.symbol, r.rank_value)))
    return CandidateSet(
        trade_date=day,
        rows=tuple(rows),
        market=market_figures(session, run.id, day, index_bars, bars.values()),
        valuation=_valuation(session, run, fetched, day),
        extras=extras,
    )
