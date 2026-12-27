"""分析の材料を会社ごとに埋める（作り直し② A 部 Task 3・判断 5。P3 の株式数の補完 `fill_shares` と同じ型）。

対象は、適格で ETF でなく CIK のある銘柄の CIK（重複を除く）のうち、`sec_analysis_state` の無いものと `failed` のもの
（`--ciks-file` の CIK はこの条件で絞る）。CIK の昇順に 1 社ずつ、companyfacts と submissions を **1 回ずつ**取り、
判断 3 の範囲の行（`analysis_facts`）と SIC（`sec_company_info`）を 1 つのトランザクションで入れて `done` にする。
同じ submissions の一覧から 8-K（`sec_8k_filings`）も入れ、そろっている最初の日を `filings_8k_from` に書く
（作り直し② B 部 判断 3）。一覧が取れていない会社（404・形が読めない）と `done` でない会社は、`filings_8k_from` を NULL にする。
10-K・10-Q の本体の名前（`sec_report_documents`）も、同じ一覧から入れる（作り直し③ B 部）。

- companyfacts が 404 → `not_found`（submissions は取らない）。取れて submissions だけ 404 なら、行は入れて SIC は NULL の `done`
- ほかの取得の失敗・読めない応答・変換の `problems`・同じ鍵で値が違う既存の行 → `failed`（その会社の行は 1 つも入れない）。
  続けて 3 回目で `gave_up`（ここでは取り直さない。その会社の次の提出の取り込みが `failed` に戻す）
- 1 社ごとに commit する。予算の秒数を超えたら、次の会社に入らずに返す（取っている 1 社は終える）
- その後、残りの予算で 8-K の項目を補う（毎日の取り込みが入れた行は項目が無い）。直近 `ITEMS_REFILL_DAYS` 日の
  行に項目の空きがある会社の submissions を 1 回ずつ取る。状態・SIC・分析の材料は変えない
- さらに残りの予算で書類の本体の名前を補う。`done` で、10-K か 10-Q の提出メタがあり、本体の行が 1 つも無い会社の
  submissions を 1 回ずつ取る（この回で取った会社は除く）。状態は変えない
- 最後に残りの予算で、後から足した配当の支払額のタグ（`PaymentsOfOrdinaryDividends`）を補う。`done` で、1 株あたり配当を
  払っているのに年度の支払額の行が無い会社の、そのタグの値（companyconcept）だけを取る。状態は変えない

⚠ 出力にも記録にも、銘柄・値・URL・応答の本文を出さない（ログは件数と例外の型だけ）。
"""

import json
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from src.market.analysis_items import DIVIDEND_PAYMENT_TAGS, DIVIDEND_PER_SHARE_TAGS
from src.market.http import FetchError
from src.market.sec_daily.convert import analysis_facts_for_company
from src.market.sec_daily.filings_8k import (
    KEEP_DAYS,
    Filings8kFormatError,
    coverage_from,
    rows_from_submissions,
    store_8k,
)
from src.market.sec_daily.ingest import _set_sic
from src.market.sec_daily.report_documents import (
    documents_from_submissions,
    store_documents,
)
from src.market.shares_import import COMPANYFACTS_URL
from src.market.submissions_import import parse_sic, submissions_url
from src.storage.facts_repo import add_analysis_facts
from src.storage.models import (
    AnalysisFact,
    Sec8kFiling,
    SecAnalysisState,
    SecReportDocument,
    Security,
    SubmissionMeta,
)

logger = logging.getLogger(__name__)

# sec_analysis_state.status（DB の CHECK と同じ。models.py）
DONE = "done"
NOT_FOUND = "not_found"
FAILED = "failed"
GAVE_UP = "gave_up"

# 続けて何回失敗したら、その会社を gave_up にするか（判断 5）
MAX_ANALYSIS_FAILURES = 3
# 項目が空の 8-K を補うのは、提出日が今日からこの日数より前でない行（過ぎた行は、取り直し続けない）
ITEMS_REFILL_DAYS = 14
# 書類の本体の名前を補う対象にする様式（提出メタにあれば、本体が入りうる）
_REPORT_FORMS = ("10-K", "10-Q")
# 配当の支払額を補う対象を決めるときに見る、期末の範囲（今日からの日数。直近の年度が入る長さ）
_PAYMENTS_LOOKBACK_DAYS = 456
_LATE_PAYMENT_TAG = "PaymentsOfOrdinaryDividends"
_CONCEPT_URL = "https://data.sec.gov/api/xbrl/companyconcept/CIK{cik:010d}/us-gaap/{tag}.json"

Fetch = Callable[[str], str]
Now = Callable[[], datetime]


@dataclass(frozen=True)
class FillSummary:
    """`fill_analysis` の結果（今回の回の数）。

    - done / not_found / failed / gave_up: 今回その状態にした会社の数
    - remaining: 予算で手を付けなかった会社の数（止まらなければ 0。後の 2 つの補いで残った会社は数えない）
    - rows: 今回新しく入れた `analysis_facts` の行の数（既にあった行は数えない）
    - items_filled: 8-K の項目の補いで、項目が埋まった行の数
    - documents_filled: 書類の本体の名前の補いで、入れた行の数
    - payments_filled: 配当の支払額の補いで、入れた行の数（`rows` には数えない）
    """

    done: int
    not_found: int
    failed: int
    gave_up: int
    remaining: int
    rows: int
    items_filled: int = 0
    documents_filled: int = 0
    payments_filled: int = 0


def eligible_analysis_ciks(session: Session) -> list[int]:
    """適格で ETF でなく CIK のある銘柄の CIK（昇順・重複なし）。"""
    rows = session.scalars(
        select(Security.cik)
        .where(
            Security.eligibility == "eligible",
            Security.is_etf.is_(False),
            Security.cik.is_not(None),
        )
        .distinct()
    )
    return sorted(cik for cik in rows if cik is not None)


def _set_state(
    session: Session,
    cik: int,
    status: str,
    *,
    failures: int,
    tried_at: datetime,
    rows: int,
    filings_8k_from: date | None = None,
) -> None:
    """状態を書く。`filings_8k_from` は渡したときだけ入る（前の値は残さない）。"""
    row = session.get(SecAnalysisState, cik)
    if row is None:
        row = SecAnalysisState(cik=cik)
        session.add(row)
    row.status = status
    row.failures = failures
    row.tried_at = tried_at
    row.rows = rows
    row.filings_8k_from = filings_8k_from


def _failure(session: Session, cik: int, failures: int, *, at: datetime, error: str) -> str:
    """失敗を記録する（続けて 3 回目で gave_up）。書いた状態を返す。commit はしない。"""
    status = GAVE_UP if failures >= MAX_ANALYSIS_FAILURES else FAILED
    _set_state(session, cik, status, failures=failures, tried_at=at, rows=0)
    logger.warning("分析の材料を埋められませんでした（%d 回目）: %s", failures, error)
    return status


def _store_filings_8k(session: Session, cik: int, listing: object, *, today: date) -> date | None:
    """submissions の一覧の 8-K を入れて、そろっている最初の日を返す（一覧が読めなければ、何も入れずに None）。

    一覧が読めなくても、会社は `failed` にしない（分析の材料は入れる）。
    """
    since = today - timedelta(days=KEEP_DAYS)
    try:
        filings = rows_from_submissions(listing, cik=cik, since=since)
    except Filings8kFormatError:
        logger.warning("8-K の一覧を読めませんでした")
        return None
    store_8k(session, filings, today=today)
    return coverage_from(listing, since=since)


def _fill_one(
    session: Session, cik: int, *, previous_failures: int, fetch: Fetch, at: datetime, listed_ciks: set[int]
) -> tuple[str, int]:
    """1 社を埋めて、書いた状態と、新しく入れた行の数を返す。commit はしない（呼び出し側が会社ごとに commit する）。

    submissions を取りに行った会社は `listed_ciks` に足す（後の 2 つの補いで、もう取らないため）。
    """
    failed_count = previous_failures + 1
    try:
        body = fetch(COMPANYFACTS_URL.format(cik=cik))
    except FetchError as exc:
        if exc.status == 404:
            _set_state(session, cik, NOT_FOUND, failures=0, tried_at=at, rows=0)
            return NOT_FOUND, 0
        return _failure(session, cik, failed_count, at=at, error=type(exc).__name__), 0
    try:
        companyfacts = json.loads(body)
    except ValueError:
        return _failure(session, cik, failed_count, at=at, error="companyfacts が JSON でない"), 0
    converted = analysis_facts_for_company(companyfacts, cik=cik)
    if converted.problems:
        return _failure(
            session, cik, failed_count, at=at, error=f"変換の問題 {len(converted.problems)} 件"
        ), 0

    sic: int | None = None
    listing: object = None  # submissions の応答（読んだ後）
    listed = False
    listed_ciks.add(cik)
    try:
        payload = fetch(submissions_url(cik))
    except FetchError as exc:
        if exc.status != 404:
            return _failure(session, cik, failed_count, at=at, error=type(exc).__name__), 0
        # submissions だけ 404: 行は入れて、SIC は分からないまま（NULL）にする
    else:
        try:
            listing = json.loads(payload)
        except ValueError:
            return _failure(session, cik, failed_count, at=at, error="submissions が JSON でない"), 0
        sic = parse_sic(listing)
        listed = True

    added = add_analysis_facts(session, converted.rows, now=at, commit=False)
    if added.conflicts:
        session.rollback()  # この会社の行は 1 つも入れない
        message = f"同じ鍵で値が違う既存の行 {len(added.conflicts)} 件"
        return _failure(session, cik, failed_count, at=at, error=message), 0
    _set_sic(session, cik, sic, at=at)
    covered = _store_filings_8k(session, cik, listing, today=at.date()) if listed else None
    store_documents(session, documents_from_submissions(listing, cik=cik))
    _set_state(
        session, cik, DONE, failures=0, tried_at=at, rows=len(converted.rows), filings_8k_from=covered
    )
    return DONE, added.new_count


def _fill_8k_items(
    session: Session,
    *,
    fetch: Fetch,
    today: date,
    wanted: set[int] | None,
    skip: set[int],
    over_budget: Callable[[], bool],
) -> int:
    """直近の 8-K に項目の空きがある会社の submissions を取って埋め、埋まった行の数を返す（1 社ごとに commit する）。

    対象は CIK の昇順（`skip` は除き、`wanted` があればその中だけ）。取れない・読めない会社は数だけを警告に出して
    次へ進む。分析の状態は変えない。取りに行った会社は `skip` に足す（書類の本体の名前の補いで、もう取らないため）。
    """
    targets = [
        cik
        for cik in session.scalars(
            select(Sec8kFiling.cik)
            .where(Sec8kFiling.items.is_(None), Sec8kFiling.filed >= today - timedelta(days=ITEMS_REFILL_DAYS))
            .distinct()
            .order_by(Sec8kFiling.cik)
        )
        if cik not in skip and (wanted is None or cik in wanted)
    ]
    filled = unavailable = 0
    for cik in targets:
        if over_budget():
            break
        skip.add(cik)
        try:
            listing = json.loads(fetch(submissions_url(cik)))
            filings = rows_from_submissions(listing, cik=cik, since=today - timedelta(days=KEEP_DAYS))
        except (FetchError, ValueError, Filings8kFormatError):
            unavailable += 1
            continue
        try:
            blank = session.scalars(
                select(Sec8kFiling).where(Sec8kFiling.cik == cik, Sec8kFiling.items.is_(None))
            ).all()
            store_8k(session, filings, today=today)
            count = sum(row.items is not None for row in blank)
            store_documents(session, documents_from_submissions(listing, cik=cik))
            session.commit()
        except BaseException:
            session.rollback()
            raise
        filled += count
    if unavailable:
        logger.warning("8-K の項目を補えなかった会社: %d 社", unavailable)
    return filled


def _fill_documents(
    session: Session,
    *,
    fetch: Fetch,
    wanted: set[int] | None,
    skip: set[int],
    over_budget: Callable[[], bool],
) -> int:
    """書類の本体の行が 1 つも無い会社の submissions を取って入れ、入れた行の数を返す（1 社ごとに commit する）。

    対象は `done` で、10-K か 10-Q の提出メタがある会社（20-F だけの会社などを毎回取り直さない）。CIK の昇順
    （`skip` は除き、`wanted` があればその中だけ）。取れない会社は数だけを警告に出して次へ進む。
    """
    reporting = select(SubmissionMeta.cik).where(SubmissionMeta.form.in_(_REPORT_FORMS))
    targets = [
        cik
        for cik in session.scalars(
            select(SecAnalysisState.cik)
            .where(
                SecAnalysisState.status == DONE,
                SecAnalysisState.cik.in_(reporting),
                SecAnalysisState.cik.not_in(select(SecReportDocument.cik)),
            )
            .order_by(SecAnalysisState.cik)
        )
        if cik not in skip and (wanted is None or cik in wanted)
    ]
    filled = unavailable = 0
    for cik in targets:
        if over_budget():
            break
        try:
            listing = json.loads(fetch(submissions_url(cik)))
        except (FetchError, ValueError):
            unavailable += 1
            continue
        try:
            count = store_documents(session, documents_from_submissions(listing, cik=cik))
            session.commit()
        except BaseException:
            session.rollback()
            raise
        filled += count
    if unavailable:
        logger.warning("書類の本体の名前を取れなかった会社: %d 社", unavailable)
    return filled


def _fill_payments(
    session: Session,
    *,
    fetch: Fetch,
    at: datetime,
    wanted: set[int] | None,
    skip: set[int],
    over_budget: Callable[[], bool],
) -> int:
    """配当の支払額のタグを、足りない会社の分だけ取って入れ、入れた行の数を返す（1 社ごとに commit する）。

    対象は `done` で、直近に 1 株あたり配当（正の値）があり、直近の年度の支払額の行が無い会社（直近の年度は、
    1 株あたり配当の年の値〔qtrs が 4〕の期末。年の値が無ければ、この範囲のどの年度でもよい）。CIK の昇順
    （`skip` は除き、`wanted` があればその中だけ）。どのタグでも出していない会社（100 社ほど）は毎回 404 になるが、
    1 社 1 回の小さな応答なので、印は持たない。取れない・入れられない会社は数だけを警告に出して次へ進む。
    """
    since = at.date() - timedelta(days=_PAYMENTS_LOOKBACK_DAYS)
    year_end = func.max(case((AnalysisFact.qtrs == 4, AnalysisFact.end)))
    paying: dict[int, date] = {
        cik: end or since
        for cik, end in session.execute(
            select(AnalysisFact.cik, year_end)
            .where(
                AnalysisFact.tag.in_(DIVIDEND_PER_SHARE_TAGS), AnalysisFact.val > 0, AnalysisFact.end >= since
            )
            .group_by(AnalysisFact.cik)
        )
    }
    reported: dict[int, date] = {
        cik: end
        for cik, end in session.execute(
            select(AnalysisFact.cik, func.max(AnalysisFact.end))
            .where(AnalysisFact.tag.in_(DIVIDEND_PAYMENT_TAGS), AnalysisFact.qtrs == 4, AnalysisFact.end >= since)
            .group_by(AnalysisFact.cik)
        )
    }
    targets = [
        cik
        for cik in session.scalars(
            select(SecAnalysisState.cik).where(SecAnalysisState.status == DONE).order_by(SecAnalysisState.cik)
        )
        if cik in paying
        and (cik not in reported or reported[cik] < paying[cik])
        and cik not in skip
        and (wanted is None or cik in wanted)
    ]
    filled = unavailable = 0
    for cik in targets:
        if over_budget():
            break
        try:
            concept = json.loads(fetch(_CONCEPT_URL.format(cik=cik, tag=_LATE_PAYMENT_TAG)))
        except FetchError as exc:
            unavailable += exc.status != 404  # 404 は、その会社がこのタグを使っていない
            continue
        except ValueError:
            unavailable += 1
            continue
        # companyfacts と同じ形に包み、同じ変換を通す
        converted = analysis_facts_for_company({"facts": {"us-gaap": {_LATE_PAYMENT_TAG: concept}}}, cik=cik)
        if converted.problems:
            unavailable += 1
            continue
        added = add_analysis_facts(session, converted.rows, now=at, commit=False)
        if added.conflicts:
            session.rollback()
            unavailable += 1
            continue
        session.commit()
        filled += added.new_count
    if unavailable:
        logger.warning("配当の支払額を補えなかった会社: %d 社", unavailable)
    return filled


def fill_analysis(
    session: Session,
    *,
    fetch: Fetch,
    now: Now,
    budget_seconds: float,
    ciks: Sequence[int] | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> FillSummary:
    """対象の会社の分析の材料を、CIK の昇順に 1 社ずつ埋める（1 社ごとに commit する）。

    `ciks` があれば、対象をその CIK だけに絞る（対象の条件は外れない）。`budget_seconds` は `clock` で数え、
    始めてから過ぎた後は、次の会社に入らずに返す（`remaining` に手を付けなかった会社の数）。
    止まるまでの結果は 1 社ごとの commit で残っているので、次の呼び出しは続きから埋める。
    会社ごとの埋めの後は、同じ予算の残りで 8-K の項目を補い（`_fill_8k_items`）、続けて書類の本体の名前を
    補い（`_fill_documents`）、最後に配当の支払額を補う（`_fill_payments`）。どれも `ciks` の絞りは同じ。
    """
    states = {row.cik: (row.status, row.failures) for row in session.scalars(select(SecAnalysisState))}
    wanted = None if ciks is None else set(ciks)
    targets = [
        cik
        for cik in eligible_analysis_ciks(session)
        if (wanted is None or cik in wanted) and (cik not in states or states[cik][0] == FAILED)
    ]
    started = clock()
    counts = {DONE: 0, NOT_FOUND: 0, FAILED: 0, GAVE_UP: 0}
    inserted = 0
    remaining = 0
    listed_ciks: set[int] = set()
    for index, cik in enumerate(targets):
        if clock() - started >= budget_seconds:
            remaining = len(targets) - index
            break
        previous_failures = states[cik][1] if cik in states else 0
        try:
            status, added = _fill_one(
                session,
                cik,
                previous_failures=previous_failures,
                fetch=fetch,
                at=now(),
                listed_ciks=listed_ciks,
            )
            session.commit()
        except BaseException:
            session.rollback()
            raise
        counts[status] += 1
        inserted += added
    just_filled = set(listed_ciks)  # companyfacts を取ったばかりの会社（足したタグも、もう入っている）
    items_filled = _fill_8k_items(
        session,
        fetch=fetch,
        today=now().date(),
        wanted=wanted,
        skip=listed_ciks,
        over_budget=lambda: clock() - started >= budget_seconds,
    )
    documents_filled = _fill_documents(
        session,
        fetch=fetch,
        wanted=wanted,
        skip=listed_ciks,
        over_budget=lambda: clock() - started >= budget_seconds,
    )
    payments_filled = _fill_payments(
        session,
        fetch=fetch,
        at=now(),
        wanted=wanted,
        skip=just_filled,
        over_budget=lambda: clock() - started >= budget_seconds,
    )
    return FillSummary(
        done=counts[DONE],
        not_found=counts[NOT_FOUND],
        failed=counts[FAILED],
        gave_up=counts[GAVE_UP],
        remaining=remaining,
        rows=inserted,
        items_filled=items_filled,
        documents_filled=documents_filled,
        payments_filled=payments_filled,
    )
