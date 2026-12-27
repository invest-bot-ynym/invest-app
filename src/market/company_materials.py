"""会社ごとの財務と配当の材料を 1 社 1 行の `company_materials` に作る（作り直し② B 部 Task 1・判断 1・2）。

次の決算の発表日の推定（C 部 Task 3。式は `src/analysis/report_dates.py`）も、この行に入れる。

材料の式は持たない（`src/analysis/financial_materials.py`・`dividend_materials.py`。一式は `analysis_inputs.py`）。
対象は、CIK があり ETF でない `securities` の全部（適格でない銘柄も持ちうる）。

作り直すのは、入力の印（下の `_input_signatures`）か定義の版が前回と違う会社と、作ってから 30 日を超えた会社だけ
（30 日は、1 年前の株式数のように日付で変わる値のため）。作れなかった会社と、対象から外れた会社の行は消す
（古い行を最新として残さない）。

⚠ 出すのは件数と例外の型だけ（銘柄・CIK・値を、出力にもログにも入れない）。
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, timedelta
from fractions import Fraction
from typing import Any

from sqlalchemy import String, case, cast, delete, func, literal, or_, select
from sqlalchemy.orm import Session

from src.analysis import dividend_materials as dividends
from src.analysis import financial_materials as financials
from src.analysis.judgement import Verdict
from src.analysis.report_dates import estimate_next_report
from src.market.analysis_inputs import build_snapshot
from src.storage.models import (
    AnalysisFact,
    CompanyMaterials,
    FinancialFact,
    Sec8kFiling,
    SecAnalysisState,
    Security,
    SharesOutstandingFact,
    SubmissionMeta,
)

logger = logging.getLogger(__name__)

MATERIALS_VERSION = "materials-5"

_REFRESH_AFTER = timedelta(days=30)
_RATIO_PLACES = 6
_BASIS_FORMS = ("10-K", "10-K/A", "10-Q", "10-Q/A")
# 会社ごとの埋め（`analysis-fill`）が済んだ状態（`analysis_fill.DONE` と同じ）
_FILLED = "done"
_UNFILLED_REASON = "配当のデータを取り直し中"
# 決算の発表の 8-K の項目（Results of Operations）
_RESULTS_ITEM = "2.02"
# 8-K で推定できないときに使う定期の報告
_PERIODIC_FORMS = ("10-K", "10-Q")
# 推定に使う提出の期間（設計 24 章）。古い 8-K だけが残る会社で、終わった年の日付から推定しない
_REPORT_HISTORY = timedelta(days=400)
# 入力の印の要素の数（`_input_signatures`）
_SIGNATURE_PARTS = 6


@dataclass(frozen=True)
class CompanyMaterialsRow:
    """`company_materials` の公開する列（入力の印と作った日時は、作り直す側が足す）。"""

    cik: int
    definition_version: str
    basis_accn: str | None
    basis_form: str | None
    basis_period_end: date | None
    basis_accepted: datetime | None
    revenue_growth: str | None
    gross_profit_growth: str | None
    gross_profit_to_assets: str | None
    gross_margin: str | None
    share_change: str | None
    asset_profit_gap: str | None
    payout_ratio: str | None
    fcf_coverage: str | None
    dps_ttm: str | None
    dps_latest: str | None
    dividend_change: str | None
    dividend_streak_years: int | None
    is_loss: bool | None
    operating_cf_falling: bool | None
    debt_rising: bool | None
    dividend_cut: str
    dividend_cut_reason: str | None
    filings_8k_from: date | None
    next_report_estimate: date | None
    next_report_source: str | None
    last_report_filed: date | None
    revenue_growth_prior: str | None


@dataclass(frozen=True)
class RefreshSummary:
    built: int
    skipped: int
    failed: int


def _ratio_text(value: Fraction | None) -> str | None:
    """小数第 6 位までの文字列。半分は 0 から遠い側へ丸める。float を通さない。"""
    if value is None:
        return None
    scale = 10**_RATIO_PLACES
    scaled = abs(value) * scale
    units = (2 * scaled.numerator + scaled.denominator) // (2 * scaled.denominator)
    sign = "-" if value < 0 and units else ""  # -0.000000 は出さない
    return f"{sign}{units // scale}.{units % scale:0{_RATIO_PLACES}d}"


def _latest_report(session: Session, cik: int, *, as_of: datetime) -> SubmissionMeta | None:
    """`as_of` までに受け付けた最新の 10-K・10-Q（`/A` を含む）。"""
    return session.scalars(
        select(SubmissionMeta)
        .where(
            SubmissionMeta.cik == cik,
            SubmissionMeta.form.in_(_BASIS_FORMS),
            SubmissionMeta.acceptance_datetime <= as_of,
        )
        .order_by(SubmissionMeta.acceptance_datetime.desc(), SubmissionMeta.accn.desc())
        .limit(1)
    ).first()


def _results_8k_dates(session: Session, cik: int, *, as_of: datetime) -> list[date]:
    """`as_of` の日までの、決算の発表の 8-K（`8-K/A` は除く）の提出日。"""
    rows = session.execute(
        select(Sec8kFiling.filed, Sec8kFiling.items).where(
            Sec8kFiling.cik == cik, Sec8kFiling.form == "8-K", Sec8kFiling.filed <= as_of.date()
        )
    )
    return [
        filed
        for filed, items in rows
        if _RESULTS_ITEM in (part.strip() for part in (items or "").split(","))
    ]


def _periodic_dates(session: Session, cik: int, *, as_of: datetime) -> list[date]:
    """`as_of` までに受け付けた 10-K・10-Q（`/A` は除く）の提出日。提出日が無い行は受付の日。"""
    rows = session.execute(
        select(SubmissionMeta.filing_date, SubmissionMeta.acceptance_datetime).where(
            SubmissionMeta.cik == cik,
            SubmissionMeta.form.in_(_PERIODIC_FORMS),
            SubmissionMeta.acceptance_datetime <= as_of,
        )
    )
    dates = (filing_date or accepted.date() for filing_date, accepted in rows)
    return [day for day in dates if day <= as_of.date()]


def _next_report(
    session: Session, cik: int, *, as_of: datetime
) -> tuple[date | None, str | None, date | None]:
    """（次の発表の推定日・使った種類・その種類の最新の提出日）。直近 400 日の提出だけを見て、8-K を先に使う。"""
    since = as_of.date() - _REPORT_HISTORY
    for source, dates_of in (("8-K", _results_8k_dates), ("10-Q", _periodic_dates)):
        dates = [day for day in dates_of(session, cik, as_of=as_of) if day >= since]
        estimate = estimate_next_report(dates)
        if estimate is not None:
            return estimate, source, max(dates)
    return None, None, None


def build_company_row(session: Session, *, cik: int, as_of: datetime) -> CompanyMaterialsRow:
    """`as_of` までに受け付けた提出だけから、1 社の行を作る（DB には書かない）。

    会社ごとの埋めが済んでいない会社は、`analysis_facts` のタグに依る列を空にし、減配は「判定できない」にする。
    毎日の取り込みが一部の提出の分だけを入れていると、値が無いのではなく違う値になりうるため
    （粗利益は「売上 − 原価」への代え、負債は次の候補のタグへ移る）。
    """
    state = session.get(SecAnalysisState, cik)
    s = build_snapshot(session, cik=cik, as_of=as_of, is_etf=False)
    basis = _latest_report(session, cik, as_of=as_of)
    cut = dividends.dividend_cut(s)
    next_report, next_source, last_filed = _next_report(session, cik, as_of=as_of)
    row = CompanyMaterialsRow(
        cik=cik,
        definition_version=MATERIALS_VERSION,
        basis_accn=basis.accn if basis else None,
        basis_form=basis.form if basis else None,
        basis_period_end=basis.report_date if basis else None,
        basis_accepted=basis.acceptance_datetime if basis else None,
        revenue_growth=_ratio_text(financials.revenue_growth(s)),
        gross_profit_growth=_ratio_text(financials.gross_profit_growth(s)),
        gross_profit_to_assets=_ratio_text(financials.gross_profit_to_assets(s)),
        gross_margin=_ratio_text(financials.gross_margin(s)),
        share_change=_ratio_text(financials.share_change(s)),
        asset_profit_gap=_ratio_text(financials.asset_profit_growth_gap(s)),
        payout_ratio=_ratio_text(dividends.payout_ratio(s)),
        fcf_coverage=_ratio_text(dividends.fcf_coverage(s)),
        # 利回りの分子（直近 4 四半期の 1 株あたり配当の合計）。終値 1 を渡すと合計そのもの
        dps_ttm=_ratio_text(dividends.dividend_yield(s, Fraction(1))),
        dps_latest=_ratio_text(dividends.latest_quarter_dividend(s)),
        dividend_change=_ratio_text(dividends.latest_dividend_change(s)),
        dividend_streak_years=dividends.dividend_streak_years(s),
        is_loss=dividends.is_loss(s),
        operating_cf_falling=dividends.operating_cf_falling(s),
        debt_rising=dividends.debt_rising(s),
        dividend_cut=cut.verdict.value,
        dividend_cut_reason=cut.reason or None,
        filings_8k_from=state.filings_8k_from if state else None,
        next_report_estimate=next_report,
        next_report_source=next_source,
        last_report_filed=last_filed,
        revenue_growth_prior=_ratio_text(financials.prior_revenue_growth(s)),
    )
    if state is not None and state.status == _FILLED:
        return row
    return replace(
        row,
        gross_profit_growth=None,
        gross_profit_to_assets=None,
        gross_margin=None,
        share_change=None,
        asset_profit_gap=None,
        payout_ratio=None,
        fcf_coverage=None,
        dps_ttm=None,
        dps_latest=None,
        dividend_change=None,
        dividend_streak_years=None,
        debt_rising=None,
        dividend_cut=Verdict.UNKNOWN.value,
        dividend_cut_reason=_UNFILLED_REASON,
        filings_8k_from=None,
    )


def _input_signatures(session: Session) -> dict[int, str]:
    """会社ごとの入力の印。表ごとに GROUP BY を 1 回ずつ（会社ごとに問い合わせない）。

    `financial_facts`・`analysis_facts`・`shares_outstanding_facts` は行数と `fetched_at` の最大、
    `submission_meta` は最新の accn（受付の順）と `fetched_at` の最大（この表だけは行を書き換えることがある）、
    `sec_analysis_state` は状態と `filings_8k_from`、`sec_8k_filings` は項目 2.02 を含む行の数と提出日の最大・
    項目が空の行の数（項目は後から埋まることがある）。どの表にも行の無い会社は、辞書に入らない。
    """
    parts: dict[int, list[str]] = {}

    def put(position: int, cik: int, *values: Any) -> None:
        parts.setdefault(cik, [""] * _SIGNATURE_PARTS)[position] = "|".join(str(v) for v in values)

    columns = (
        (FinancialFact.cik, FinancialFact.fetched_at),
        (AnalysisFact.cik, AnalysisFact.fetched_at),
        (SharesOutstandingFact.cik, SharesOutstandingFact.fetched_at),
    )
    for position, (cik_column, fetched_column) in enumerate(columns):
        for cik, count, fetched in session.execute(
            select(cik_column, func.count(), func.max(fetched_column)).group_by(cik_column)
        ):
            put(position, cik, count, fetched)
    latest = cast(SubmissionMeta.acceptance_datetime, String) + "|" + SubmissionMeta.accn
    for cik, accn, fetched in session.execute(
        select(SubmissionMeta.cik, func.max(latest), func.max(SubmissionMeta.fetched_at)).group_by(
            SubmissionMeta.cik
        )
    ):
        put(3, cik, accn, fetched)
    for cik, status, filings_from in session.execute(
        select(SecAnalysisState.cik, SecAnalysisState.status, SecAnalysisState.filings_8k_from)
    ):
        put(4, cik, status, filings_from)
    items = func.coalesce(Sec8kFiling.items, "")
    listed = literal(",") + func.replace(items, " ", "") + ","
    results = listed.like(f"%,{_RESULTS_ITEM},%")
    blank = items == ""
    for cik, count, latest_filed, blanks in session.execute(
        select(
            Sec8kFiling.cik,
            func.sum(case((results, 1), else_=0)),
            func.max(case((results, Sec8kFiling.filed))),
            func.sum(case((blank, 1), else_=0)),
        )
        .where(or_(results, blank))
        .group_by(Sec8kFiling.cik)
    ):
        put(5, cik, count, latest_filed, blanks)
    return {cik: _digest(values) for cik, values in parts.items()}


def _digest(values: list[str]) -> str:
    return hashlib.sha256("\n".join(values).encode("utf-8")).hexdigest()


def _delete_row(session: Session, cik: int) -> None:
    session.execute(delete(CompanyMaterials).where(CompanyMaterials.cik == cik))
    session.commit()


def refresh_company_materials(session: Session, *, now: datetime) -> RefreshSummary:
    """変わった会社の行だけを作り直す（1 社ずつ commit する）。

    1 社の例外は `failed` に数え、行を消して次へ進む（`KeyboardInterrupt` などは止める）。
    """
    targets = sorted(
        cik
        for cik in session.scalars(
            select(Security.cik).where(Security.is_etf.is_(False), Security.cik.is_not(None)).distinct()
        )
        if cik is not None
    )
    signatures = _input_signatures(session)
    stored = {
        cik: (version, signature, computed_at)
        for cik, version, signature, computed_at in session.execute(
            select(
                CompanyMaterials.cik,
                CompanyMaterials.definition_version,
                CompanyMaterials.input_signature,
                CompanyMaterials.computed_at,
            )
        )
    }
    for cik in stored.keys() - set(targets):  # 対象から外れた会社
        _delete_row(session, cik)

    built = skipped = failed = 0
    empty = _digest([""] * _SIGNATURE_PARTS)
    for cik in targets:
        signature = signatures.get(cik, empty)
        previous = stored.get(cik)
        if (
            previous is not None
            and previous[:2] == (MATERIALS_VERSION, signature)
            and now - previous[2] <= _REFRESH_AFTER
        ):
            skipped += 1
            continue
        try:
            row = build_company_row(session, cik=cik, as_of=now)
            session.merge(CompanyMaterials(**asdict(row), input_signature=signature, computed_at=now))
            session.commit()
        except Exception as exc:
            session.rollback()
            # ⚠ traceback と例外の文は出さない（値が入りうる）
            logger.warning("会社の材料を作れませんでした（%s）", type(exc).__name__)
            _delete_row(session, cik)
            failed += 1
        else:
            built += 1
    return RefreshSummary(built=built, skipped=skipped, failed=failed)
