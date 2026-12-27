"""1 社の財務の一式（`FinancialSnapshot`）を DB から組む（作り直し② A 部 Task 8。設計 4 章）。

⚠ **このモジュールは材料の式を持たない。** 式は `src/analysis/financial_materials.py` にある。
ここがやるのは、ある時点（`as_of`）までに受け付けた提出だけを、今の `src/scoring/` の部品
（決算期の扱い・四半期への直し・FY・残高）と `shares_outstanding_at` で読んで束ねること。

読み方:
- 決算期末の月は `resolve_fye_month`。決まらなければ期間の値と FY の値は全部 None（推測で 12 を当てない）
- 期間の値は `newest_quarter_chain`（最新から続く四半期を最大 8 つ）から作る
- FY の値は `select_fy_facts`（いちばん新しい年度末を持つタグ）、残高は `normalize_balance`、株式数は `shares_outstanding_at`
- 四半期の並び・FCF・FY の値は、最新の提出の期末より古ければ「直近」として使わない（値が無いのと同じ。
  `_QUARTER_MAX_AGE_MONTHS`・`_FY_MAX_AGE_MONTHS`）
- ETF（`is_etf=True`）は個別企業の財務を当てないので、何も読まずに空の一式を返す
"""

from __future__ import annotations

import calendar
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime
from fractions import Fraction
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.analysis.dividend_materials import month_index
from src.analysis.financial_materials import (
    DividendSeries,
    FilingDividends,
    FinancialSnapshot,
    QuarterPoint,
)
from src.analysis.judgement import growth
from src.market.facts_provider import DbFactsProvider
from src.market.financial_inputs import resolve_fye_month
from src.market.shares_outstanding import SharesAvailable, shares_outstanding_at
from src.scoring.fcf import build_fcf_quarters, build_fcf_ttm
from src.scoring.metrics import _select_latest_balance_end
from src.scoring.normalize import (
    FactsProvider,
    newest_quarter_chain,
    normalize_balance,
    select_fy_facts,
)
from src.scoring.periods import is_consecutive_on_grid
from src.scoring.point_in_time import ALLOWED_FORMS, CandidateFact
from src.scoring.provenance import QuarterValue
from src.scoring.tag_selection import SPECS
from src.scoring.values import Available
from src.storage.models import SubmissionMeta
from src.storage.submissions_repo import acceptance_map

# True なら、`GrossProfit` の無い期を「売上 − cost_of_revenue」で組む（四半期の並びと TTM の両方）。
# False なら代えない（`GrossProfit` がある期だけ）。Task 5 の被覆の数え（2026-12-20）で、金融以外の会社のうち
# 窓の中に `GrossProfit` を持つのが 38.7% と 70% 未満だったので True にした（結果の文書の 1 節の②）。
GROSS_PROFIT_FALLBACK = True

# 四半期の並びの長さ（`newest_quarter_chain` と同じ）
_MAX_QUARTERS = 8

# 提出ごとの配当（`FilingDividends`）に空の欄で入れる提出メタの様式（訂正は値のあるときだけ入る）
_EMPTY_FILING_FORMS = ("10-K", "10-Q")

# 「直近の四半期・直近の年度」として使ってよい古さ（最新の提出の期末からの月数）。会社がタグの報告をやめると、
# 何年も前の期が並びの最新になるため、古い期は値が無いのと同じに扱う（2026-06-30 の時点の 1,133 社のうち、
# 売上の最新の四半期が 12 か月以上古い会社が 36 社あった）。
# 四半期は、期末の月のずれの分だけ許す。年度は、第 3 四半期の提出までは前の年度末が直近（9 か月 + ずれ）
_QUARTER_MAX_AGE_MONTHS = 1
_FY_MAX_AGE_MONTHS = 11


def _empty_snapshot(as_of: datetime, *, is_etf: bool) -> FinancialSnapshot:
    return FinancialSnapshot(
        as_of=as_of,
        is_etf=is_etf,
        revenue_q=(),
        gross_profit_q=(),
        revenue_ttm=None,
        gross_profit_ttm=None,
        fcf_ttm=None,
        net_income_ttm=None,
        total_assets=None,
        total_assets_prior_fy=None,
        stockholders_equity=None,
        shares=None,
        operating_income_fy=None,
        operating_income_prior_fy=None,
        depreciation_fy=None,
        depreciation_prior_fy=None,
        total_assets_fy=None,
    )


def _quarter_map(quarters: tuple[QuarterValue, ...]) -> dict[date, Fraction]:
    return {q.end: Fraction(q.val, q.scale) for q in quarters}


def _chain(values: Mapping[date, Fraction], *, fye_month: int) -> tuple[QuarterPoint, ...]:
    """最新の四半期から、決算期末の並びが続いている間だけ最大 8 つ遡る（古い順）。"""
    ends = sorted(values)
    if not ends:
        return ()
    run = [ends[-1]]
    for end in reversed(ends[:-1]):
        if len(run) == _MAX_QUARTERS or not is_consecutive_on_grid(
            end, run[-1], fye_month=fye_month
        ):
            break
        run.append(end)
    return tuple(QuarterPoint(end, values[end]) for end in reversed(run))


def _latest_report_month(session: Session, cik: int, *, as_of: datetime) -> int | None:
    """`as_of` までに受け付けた 10-K・10-Q（訂正を含む）の、いちばん新しい期末の月の番号。提出メタが無ければ None。

    受付の順ではなく期末の順で見る（古い期の訂正が後から出ても、最新の期末は戻らない）。
    """
    latest = session.scalar(
        select(func.max(SubmissionMeta.report_date)).where(
            SubmissionMeta.cik == cik,
            SubmissionMeta.form.in_(ALLOWED_FORMS),
            SubmissionMeta.acceptance_datetime <= as_of,
        )
    )
    return None if latest is None else month_index(latest)


def _is_recent(end: date, report_month: int | None, *, max_age: int) -> bool:
    """`end` が、最新の提出の期末から `max_age` か月以内か。最新の提出が分からなければ確かめない（True）。"""
    return report_month is None or report_month - month_index(end) <= max_age


def _recent_chain(
    values: Mapping[date, Fraction], *, fye_month: int, report_month: int | None
) -> tuple[QuarterPoint, ...]:
    """`_chain` の並び。いちばん新しい四半期が最新の提出より古ければ空。"""
    points = _chain(values, fye_month=fye_month)
    if points and not _is_recent(points[-1].end, report_month, max_age=_QUARTER_MAX_AGE_MONTHS):
        return ()
    return points


QuarterMetric = Literal["revenue", "operating_income", "net_income"]
QUARTER_METRICS: tuple[QuarterMetric, ...] = ("revenue", "operating_income", "net_income")


@dataclass(frozen=True)
class QuarterPair:
    """直近の四半期と、前の年の同じ四半期（4 つ前）の値。`change` は前の年が 0 以下なら None。"""

    metric: QuarterMetric
    end: date
    value: Fraction
    prior_end: date
    prior_value: Fraction
    change: Fraction | None


def quarter_pairs(session: Session, *, cik: int, as_of: datetime) -> tuple[QuarterPair, ...]:
    """`as_of` までに受け付けた提出から、四半期の比べを組む。

    並びが 1 年続いていない指標・最新の提出より古い指標は出さない。粗利益は、端末に四半期の額が無いので扱わない。
    """
    fye_month = resolve_fye_month(session, cik=cik, as_of=as_of)
    if fye_month is None:
        return ()
    provider = DbFactsProvider(session, cik=cik)
    report_month = _latest_report_month(session, cik, as_of=as_of)
    pairs = []
    for metric in QUARTER_METRICS:
        values = _quarter_map(newest_quarter_chain(metric, provider, as_of=as_of, fye_month=fye_month))
        points = _recent_chain(values, fye_month=fye_month, report_month=report_month)
        if len(points) < 5:
            continue
        now, before = points[-1], points[-5]
        pairs.append(
            QuarterPair(metric, now.end, now.value, before.end, before.value, growth(now.value, before.value))
        )
    return tuple(pairs)


def _recent_fy_end(values: Mapping[date, Fraction], *, report_month: int | None) -> date | None:
    """年度の値のうち、いちばん新しい年度末。直近の年度と言えないほど古ければ None。"""
    if not values:
        return None
    end = max(values)
    return end if _is_recent(end, report_month, max_age=_FY_MAX_AGE_MONTHS) else None


def _ttm(points: tuple[QuarterPoint, ...]) -> Fraction | None:
    """並びの最新 4 つの合計。4 つに満たなければ None（並びは続いているので、4 つで 1 年）。"""
    if len(points) < 4:
        return None
    return sum((p.value for p in points[-4:]), Fraction(0))


def _fcf_ttm(
    operating_cash_flow: tuple[QuarterValue, ...],
    capex: tuple[QuarterValue, ...],
    *,
    fye_month: int,
    report_month: int | None,
) -> Fraction | None:
    """営業 CF と CapEx を期間が一致する四半期ごとに引いてから、最新 4 つを合計する（TTM どうしを引かない）。"""
    fcf_quarters = build_fcf_quarters(operating_cash_flow, capex)
    if not isinstance(fcf_quarters, tuple) or not fcf_quarters:
        return None
    ordered = sorted(fcf_quarters, key=lambda q: q.end)
    if not _is_recent(ordered[-1].end, report_month, max_age=_QUARTER_MAX_AGE_MONTHS):
        return None
    run = [ordered[-1]]
    for q in reversed(ordered[:-1]):
        if len(run) == 4 or not is_consecutive_on_grid(q.end, run[-1].end, fye_month=fye_month):
            break
        run.append(q)
    if len(run) < 4:
        return None
    ttm = build_fcf_ttm(tuple(reversed(run)))
    if not isinstance(ttm, Available):
        return None
    return Fraction(ttm.value.val, ttm.value.scale)


def _balance(provider: FactsProvider, name: str, *, end: date | None, as_of: datetime) -> Fraction | None:
    if end is None:
        return None
    result = normalize_balance(name, provider, ttm_end=end, as_of=as_of)
    if not isinstance(result, Available):
        return None
    return Fraction(result.value.val, result.value.scale)


def _month_end(year: int, month: int) -> date:
    return date(year, month, calendar.monthrange(year, month)[1])


def _year_before(end: date) -> date:
    """年度末の 1 年前（同じ月の末日）。"""
    return _month_end(end.year - 1, end.month)


def _fy_values(
    provider: FactsProvider, name: str, *, as_of: datetime, fye_month: int
) -> dict[date, Fraction]:
    """FY の値を年度末ごとに（いちばん新しい年度末を持つタグ。同じ新しさなら優先順）。

    優先順だけで選ぶと、会社がタグを替えたとき、上のタグに残った古い年度を拾って最新の年度を落とす
    （`newest_quarter_chain` と同じ理由）。タグは混ぜない。
    """
    spec = SPECS[name]
    best: dict[date, Fraction] = {}
    for tag in spec.tag_priority:
        facts = select_fy_facts(provider, spec, tag, as_of=as_of, fye_month=fye_month)
        values = {f.end: Fraction(f.val, f.scale) for f in facts}
        if values and (not best or max(values) > max(best)):
            best = values
    return best


def _shares(session: Session, cik: int, *, on: date) -> Fraction | None:
    result = shares_outstanding_at(session, cik, price_as_of=on)
    if not isinstance(result, SharesAvailable):
        return None
    return Fraction(result.val)


def _received(
    provider: FactsProvider, name: str, tag: str, *, as_of: datetime
) -> dict[str, list[CandidateFact]]:
    """`SPECS[name]` の `tag` の値を、`as_of` までに受け付けた提出ごとに（accn → 候補）。

    `normalize_*` と違い、1 つの期間の値を 1 つに絞らない。同じ期間でも提出ごとに値が違う（分割・訂正）ので、
    提出ごとの値が要る（配当は同じ提出の中で比べる。判断 11）。
    """
    spec = SPECS[name]
    grouped: dict[str, list[CandidateFact]] = {}
    for c in provider.candidates(taxonomy=spec.taxonomy, tag=tag, unit=spec.unit):
        if c.form in ALLOWED_FORMS and c.acceptance is not None and c.acceptance <= as_of:
            grouped.setdefault(c.accn, []).append(c)
    return grouped


def _average_shares(
    provider: FactsProvider, *, as_of: datetime, report_month: int | None
) -> tuple[Fraction | None, Fraction | None]:
    """期中平均の株式数の（今期, 前年同期）。値を載せた最新の提出 1 つの中だけで比べる。

    期末で終わる期間のうち、1 年前の同じ長さの期間の値も載っている、いちばん短いもの（10-Q は四半期、
    10-K は年のことが多い）。最新の提出より古い期の値しか無いときと、組がそろわないときは（None, None）。
    """
    grouped = _received(provider, "average_shares", SPECS["average_shares"].tag_priority[0], as_of=as_of)
    if not grouped:
        return None, None

    def newness(candidates: list[CandidateFact]) -> tuple[int, datetime, str]:
        accepted = candidates[0].acceptance
        assert accepted is not None  # `_received` が絞っている
        return max(month_index(c.end) for c in candidates), accepted, candidates[0].accn

    latest = max(grouped.values(), key=newness)
    end = max(c.end for c in latest)
    if not _is_recent(end, report_month, max_age=_QUARTER_MAX_AGE_MONTHS):
        return None, None
    month = month_index(end)
    values = {(month - month_index(c.end), c.qtrs): Fraction(c.val, c.scale) for c in latest}
    for qtrs in (1, 2, 3, 4):
        now, before = values.get((0, qtrs)), values.get((12, qtrs))
        if now is not None and before is not None:
            return now, before
    return None, None


def _dividend_series(candidates: list[CandidateFact], month: int) -> DividendSeries:
    """1 つの提出の 1 株あたり配当を、今期・前年同期・年の値・累計に分ける（月は期末の月の番号）。"""
    current: list[QuarterPoint] = []
    prior: list[QuarterPoint] = []
    annual: list[QuarterPoint] = []
    cumulative: dict[int, dict[int, Fraction]] = {}  # 期末からの月数 → qtrs → 値
    for c in candidates:
        back = month - month_index(c.end)
        value = Fraction(c.val, c.scale)
        point = QuarterPoint(c.end, value)
        if c.qtrs == 1 and 0 <= back <= 11:
            current.append(point)
        elif c.qtrs == 1 and 12 <= back <= 23:
            prior.append(point)
        if c.qtrs == 4 and back in (0, 12, 24):
            annual.append(point)
        if c.qtrs in (1, 2, 3, 4) and back in (0, 12):
            cumulative.setdefault(back, {})[c.qtrs] = value
    longest = max(cumulative.get(0, {}), default=None)  # 期末で終わる期間のうち一番長いもの
    return DividendSeries(
        current=tuple(sorted(current, key=lambda p: p.end)),
        prior_year=tuple(sorted(prior, key=lambda p: p.end)),
        annual=tuple(sorted(annual, key=lambda p: p.end)),
        ytd_current=cumulative[0][longest] if longest is not None else None,
        ytd_prior_year=cumulative.get(12, {}).get(longest) if longest is not None else None,
    )


def _payments_zero(by_tag: list[dict[str, list[CandidateFact]]], accn: str, month: int) -> bool | None:
    """`PaymentsOfDividends*`（優先順で最初に値のあるタグ）の、提出の期末で終わる期間の値に 0 があるか。"""
    for grouped in by_tag:
        values = [c for c in grouped.get(accn, ()) if month_index(c.end) == month]
        if values:
            return any(c.val == 0 for c in values)
    return None


def _spinoff_year(grouped: dict[str, list[CandidateFact]], accn: str, month: int) -> Fraction | None:
    """スピンオフの年の値（提出の期末で終わる期間のうち一番長いもの。10-K なら年の値）。"""
    values = [c for c in grouped.get(accn, ()) if month_index(c.end) == month]
    if not values:
        return None
    longest = max(values, key=lambda c: c.qtrs)
    return Fraction(longest.val, longest.scale)


def _dividend_filings(
    session: Session, provider: DbFactsProvider, *, cik: int, as_of: datetime
) -> tuple[FilingDividends, ...]:
    """`as_of` までに受け付けた提出ごとの 1 株あたり配当（古い順。値の無い 10-K・10-Q も空の欄で入る）。

    提出の期末は提出メタの報告日（無ければ値の最も新しい期末）。受付の時刻は provider と同じ決め方。
    """
    declared_spec, paid_spec = SPECS["dps_declared"], SPECS["dps_paid"]
    declared = _received(provider, "dps_declared", declared_spec.tag_priority[0], as_of=as_of)
    paid = _received(provider, "dps_paid", paid_spec.tag_priority[0], as_of=as_of)
    payments = [
        _received(provider, "dividends_paid", tag, as_of=as_of)
        for tag in SPECS["dividends_paid"].tag_priority
    ]
    spinoff = _received(
        provider, "spinoff_transaction", SPECS["spinoff_transaction"].tag_priority[0], as_of=as_of
    )
    meta = acceptance_map(session, cik)

    filings: list[FilingDividends] = []
    accns = {*declared, *paid, *spinoff, *(a for grouped in payments for a in grouped)}
    for accn in accns:
        everything = [
            c
            for grouped in (declared, paid, spinoff, *payments)
            for c in grouped.get(accn, ())
        ]
        sample = everything[0]
        if sample.acceptance is None or sample.form is None:
            continue  # `_received` が絞っているので来ない（型の絞り込み）
        report_date = meta[accn].report_date if accn in meta else None
        end = report_date or max(c.end for c in everything)
        month = month_index(end)
        declared_series = _dividend_series(declared.get(accn, []), month)
        filings.append(
            FilingDividends(
                accn=accn,
                accepted=sample.acceptance,
                form=sample.form,
                current=declared_series.current,
                prior_year=declared_series.prior_year,
                annual=declared_series.annual,
                ytd_current=declared_series.ytd_current,
                ytd_prior_year=declared_series.ytd_prior_year,
                paid=_dividend_series(paid.get(accn, []), month),
                period_end=end,
                payments_zero=_payments_zero(payments, accn, month),
                spinoff_year=_spinoff_year(spinoff, accn, month),
            )
        )
    # 値の無い 10-K・10-Q も入れる（最新の提出が配当を報告していないことを、材料の側で見分けるため）
    for accn, m in meta.items():
        if (
            accn not in accns
            and m.form in _EMPTY_FILING_FORMS
            and m.acceptance_datetime is not None
            and m.acceptance_datetime <= as_of
        ):
            filings.append(
                FilingDividends(
                    accn=accn, accepted=m.acceptance_datetime, form=m.form, period_end=m.report_date
                )
            )
    return tuple(sorted(filings, key=lambda f: (f.accepted, f.accn)))


def _debt_pair(
    provider: FactsProvider, *, end: date | None, prior_end: date | None, as_of: datetime
) -> tuple[Fraction | None, Fraction | None]:
    """有利子負債（`total_debt` → `long_term_debt` → `liabilities` の順）の最新の年度末と前の年度末の残高。

    差の符号を見るので、2 つの年度末がそろう最初のタグの組を使う（タグを混ぜない）。
    """
    for name in ("total_debt", "long_term_debt", "liabilities"):
        now = _balance(provider, name, end=end, as_of=as_of)
        before = _balance(provider, name, end=prior_end, as_of=as_of)
        if now is not None and before is not None:
            return now, before
    return None, None


def build_snapshot(
    session: Session, *, cik: int, as_of: datetime, is_etf: bool
) -> FinancialSnapshot:
    """`as_of` までに受け付けた提出だけから、1 社の財務の一式を組む。"""
    if is_etf:
        return _empty_snapshot(as_of, is_etf=True)

    provider = DbFactsProvider(session, cik=cik)
    fye_month = resolve_fye_month(session, cik=cik, as_of=as_of)

    # 残高と株式数はグリッドに依らない（時点の値）ので、月が決まらなくても読む
    balance_end, _, _ = _select_latest_balance_end(provider, as_of=as_of)
    total_assets = _balance(provider, "total_assets", end=balance_end, as_of=as_of)
    stockholders_equity = _balance(provider, "stockholders_equity", end=balance_end, as_of=as_of)
    shares = _shares(session, cik, on=as_of.date())
    report_month = _latest_report_month(session, cik, as_of=as_of)
    average_shares, average_shares_year_ago = _average_shares(
        provider, as_of=as_of, report_month=report_month
    )

    base = replace(
        _empty_snapshot(as_of, is_etf=False),
        total_assets=total_assets,
        stockholders_equity=stockholders_equity,
        shares=shares,
        average_shares=average_shares,
        average_shares_year_ago=average_shares_year_ago,
        # 提出ごとの配当は決算期末の月に依らない（期末は提出メタか値から決める）ので、月が決まらなくても読む
        dividend_filings=_dividend_filings(session, provider, cik=cik, as_of=as_of),
    )
    if fye_month is None:
        return base  # 期間の値と FY の値は全部 None（推測で 12 を当てない）

    def period(name: str) -> tuple[QuarterValue, ...]:
        return newest_quarter_chain(name, provider, as_of=as_of, fye_month=fye_month)

    revenue = _quarter_map(period("revenue"))
    gross_profit = _quarter_map(period("gross_profit"))
    if GROSS_PROFIT_FALLBACK:
        cost = _quarter_map(period("cost_of_revenue"))
        for end, value in revenue.items():
            if end not in gross_profit and end in cost:
                gross_profit[end] = value - cost[end]

    def recent_chain(values: Mapping[date, Fraction]) -> tuple[QuarterPoint, ...]:
        return _recent_chain(values, fye_month=fye_month, report_month=report_month)

    revenue_q = recent_chain(revenue)
    if revenue_q:
        # 粗利益は companyfacts から、売上は毎日の取り込みから入る。検疫になった提出などで粗利益だけが新しいとき、
        # 期の違う合計を割らないように、売上の最新の四半期までで切る
        latest = revenue_q[-1].end
        gross_profit = {end: value for end, value in gross_profit.items() if end <= latest}
    gross_profit_q = recent_chain(gross_profit)
    net_income_q = recent_chain(_quarter_map(period("net_income")))

    # FY の値: 最新の年度末は営業利益の FY から決める。前年度は 1 年前の年度末の値だけを使う
    operating = _fy_values(provider, "operating_income", as_of=as_of, fye_month=fye_month)
    depreciation = _fy_values(provider, "depreciation_amortization", as_of=as_of, fye_month=fye_month)
    fy_end = _recent_fy_end(operating, report_month=report_month)
    prior_end = _year_before(fy_end) if fy_end is not None else None

    # 配当の材料の年度の値（設計 4 章）。最新の年度末は営業利益の FY から決める（無ければ純利益の FY）
    net_income_fy = _fy_values(provider, "net_income", as_of=as_of, fye_month=fye_month)
    div_end = fy_end or _recent_fy_end(net_income_fy, report_month=report_month)
    div_prior_end = _year_before(div_end) if div_end is not None else None
    dividends_paid = _fy_values(provider, "dividends_paid", as_of=as_of, fye_month=fye_month)
    operating_cf = _fy_values(provider, "operating_cash_flow", as_of=as_of, fye_month=fye_month)
    capex = _fy_values(provider, "capex", as_of=as_of, fye_month=fye_month)
    cf_now = operating_cf.get(div_end) if div_end is not None else None
    cf_before = operating_cf.get(div_prior_end) if div_prior_end is not None else None
    capex_now = capex.get(div_end) if div_end is not None else None
    debt_now, debt_before = _debt_pair(provider, end=div_end, prior_end=div_prior_end, as_of=as_of)

    return replace(
        base,
        revenue_q=revenue_q,
        gross_profit_q=gross_profit_q,
        revenue_ttm=_ttm(revenue_q),
        gross_profit_ttm=_ttm(gross_profit_q),
        net_income_ttm=_ttm(net_income_q),
        fcf_ttm=_fcf_ttm(
            period("operating_cash_flow"),
            period("capex"),
            fye_month=fye_month,
            report_month=report_month,
        ),
        total_assets_fy=_balance(provider, "total_assets", end=fy_end, as_of=as_of),
        total_assets_prior_fy=_balance(provider, "total_assets", end=prior_end, as_of=as_of),
        operating_income_fy=operating.get(fy_end) if fy_end is not None else None,
        operating_income_prior_fy=operating.get(prior_end) if prior_end is not None else None,
        depreciation_fy=depreciation.get(fy_end) if fy_end is not None else None,
        depreciation_prior_fy=depreciation.get(prior_end) if prior_end is not None else None,
        dividends_paid_fy=dividends_paid.get(div_end) if div_end is not None else None,
        net_income_fy=net_income_fy.get(div_end) if div_end is not None else None,
        # FCF は営業 CF − CapEx の絶対値（`src/scoring/fcf.py` の `normalize_capex` と同じ向き）
        fcf_fy=cf_now - abs(capex_now) if cf_now is not None and capex_now is not None else None,
        operating_cf_fy=cf_now,
        operating_cf_prior_fy=cf_before,
        debt_fy_end=debt_now,
        debt_prior_fy_end=debt_before,
    )
