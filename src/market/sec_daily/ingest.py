"""毎日の決算の取り込み: 提出 1 件・追いつき・株式数の取り直し（P3 Task 5・判断 7・8・22・28）。

- `ingest_filing`: 提出 1 件の companyfacts と submissions を取り、提出メタ・財務の行・株式数を
  **1 つの保存点の中で**入れる。検査に落ちた提出は何も入れずに検疫（`quarantined`）として記録する。
  通す・捨てるの操作は作らない。検疫が解消するのは、種を入れ替えたときにその提出の行が FSDS から入っていた場合だけ。
  同じ保存点の中で、分析の材料（`analysis_facts`）と SIC（`sec_company_info`。`ingested` の経路だけ）も入れる。
  SIC と同じ経路で、submissions にある 10-K・10-Q の本体の名前（`sec_report_documents`）も入れる。
  分析の側の問題は検疫にせず、その提出の分析の行を入れずに、会社の `sec_analysis_state` を `failed` にする
  （作り直し② A 部 判断 6）。検疫になった提出は、経路を問わず会社の状態を `failed` にする
  （分析の行を入れないので、会社ごとの埋めで取り直す。裁定 7）
- `catch_up`: `sec_daily_state.through` の翌日から指定の日までの平日を古い順に取り込む。1 日が全部済んでから
  `through` を進める。途中で失敗したら、その日は進めずに例外（済んだ提出は記録があるので二重に入らない）。
  その日の 8-K の一覧（`sec_8k_filings`）は、`through` を進めるのと同じ commit で入れる（B 部 判断 3）
- `fill_shares`・`shares_ready`: 適格な銘柄の発行済株式数を、全社ぶん持つ（記録の無い会社と失敗した会社を取り直す）

⚠ SEC への取得は `fetch`（`cli.build_fetch`。1 秒 8 回の `RateLimiter` を通る）。User-Agent は呼び出し側が持つ。
⚠ 取得の失敗（404 以外の `FetchError`）は例外のまま外へ出す。その提出の記録は書かない（次の回でやり直す）。
"""

import json
import logging
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.market.http import FetchError
from src.market.sec_daily import SecDailyError
from src.market.sec_daily.convert import (
    AnalysisConverted,
    analysis_facts_for_filing,
    facts_for_filing,
    parse_shares,
)
from src.market.sec_daily.filings_8k import rows_from_index, store_8k
from src.market.sec_daily.holidays import is_edgar_closed
from src.market.sec_daily.index import (
    Filing,
    FullIndex,
    fetch_quarter_index,
    filings_for_day,
    quarter_of,
)
from src.market.sec_daily.report_documents import (
    ReportDocument,
    documents_from_submissions,
    store_documents,
)
from src.market.shares_import import COMPANYFACTS_URL, _insert_rows
from src.market.shares_outstanding import SharesRow
from src.market.submissions_import import (
    SubmissionsFormatError,
    find_filing,
    merge_filing_without_commit,
    parse_sic,
    submissions_url,
)
from src.storage.facts_repo import FactInput, add_analysis_facts, add_facts
from src.storage.models import (
    SecAnalysisState,
    SecCompanyInfo,
    SecDailyFiling,
    SecDailyState,
    SecSharesState,
    Security,
    SubmissionMeta,
)
from src.storage.submissions_repo import SOURCE_FSDS, ParsedFiling

logger = logging.getLogger(__name__)

# sec_daily_filings.status（DB の CHECK と同じ。models.py）
INGESTED = "ingested"
PRESENT = "present"
NO_FACTS = "no_facts"
QUARANTINED = "quarantined"
# sec_shares_state.status（同上）
SHARES_OK = "ok"
SHARES_NO_VALUE = "no_value"
SHARES_NOT_FOUND = "not_found"
SHARES_FAILED = "failed"
SHARES_GAVE_UP = "gave_up"
# sec_analysis_state.status（DB の CHECK と同じ。models.py。ここで使うのは failed だけ）
ANALYSIS_FAILED = "failed"

# catch_up が止まった理由（`CatchUp.stopped`）
STOPPED_UNPUBLISHED = "unpublished"
STOPPED_MAX_DAYS = "max_days"

# 続けて何回失敗したら、その会社を gave_up にするか（判断 8）
MAX_SHARES_FAILURES = 3
# 検疫の理由は manifest（公開）に載るので、長さを抑える
_REASON_LIMIT = 300
_REASON_PROBLEMS = 3

Fetch = Callable[[str], str]
Now = Callable[[], datetime]


@dataclass(frozen=True)
class CatchUp:
    """`catch_up` の結果。

    - days: 今回処理した営業日の数（土日と EDGAR の休みの日は数えない）
    - filings: 今回の日の、財務の計算に使う様式の提出の数（記録済みのものも数える）
    - statuses: 提出の状態ごとの数
    - through: 今の `sec_daily_state.through`
    - stopped: 目標まで届かず止まった理由（`unpublished`＝full-index にまだ出ていない日・`max_days`）。届いたら None
    """

    days: int
    filings: int
    statuses: Counter[str]
    through: date
    stopped: str | None


@dataclass(frozen=True)
class FillShares:
    """`fill_shares` の結果。statuses は今回の取得の結果（`SHARES_*`）の数。

    - stopped_by_budget: 時間の上限（`budget_seconds`）で、対象の途中で止まったか
    - remaining: 上限で止まったときに、手を付けなかった会社の数（止まらなければ 0）
    """

    targets: int
    inserted_rows: int
    statuses: Counter[str]
    stopped_by_budget: bool = False
    remaining: int = 0


def _reason_text(problems: list[str] | tuple[str, ...]) -> str:
    text = "；".join(problems[:_REASON_PROBLEMS])
    if len(problems) > _REASON_PROBLEMS:
        text += f"（ほか {len(problems) - _REASON_PROBLEMS} 件）"
    return text[:_REASON_LIMIT]


def _has_fsds_meta(session: Session, accn: str) -> bool:
    """その accn に、FSDS が入れた提出メタがあるか（FSDS は 1 件の提出を丸ごと入れるので、あれば行はそろっている）。"""
    return (
        session.scalars(
            select(SubmissionMeta.id)
            .where(SubmissionMeta.accn == accn, SubmissionMeta.metadata_source == SOURCE_FSDS)
            .limit(1)
        ).first()
        is not None
    )


def _set_shares_state(
    session: Session, cik: int, status: str, *, failures: int, tried_at: datetime
) -> None:
    row = session.get(SecSharesState, cik)
    if row is None:
        session.add(SecSharesState(cik=cik, status=status, failures=failures, tried_at=tried_at))
    else:
        row.status = status
        row.failures = failures
        row.tried_at = tried_at


def _store_shares(
    session: Session, cik: int, shares: tuple[SharesRow, ...], *, at: datetime
) -> tuple[str, int]:
    """株式数の行を入れ、記録を ok（行がある）か no_value（無い）にする。（状態, 入れた行数）を返す。commit はしない。"""
    inserted = _insert_rows(session, cik, shares, fetched_at=at) if shares else 0
    status = SHARES_OK if shares else SHARES_NO_VALUE
    _set_shares_state(session, cik, status, failures=0, tried_at=at)
    return status, inserted


def _add_record(
    session: Session,
    filing: Filing,
    status: str,
    *,
    at: datetime,
    reason: str = "",
    accepted: datetime | None = None,
) -> SecDailyFiling:
    record = SecDailyFiling(
        accn=filing.accn, cik=filing.cik, form=filing.form, filed=filing.filed,
        accepted=accepted, status=status, reason=reason, processed_at=at,
    )  # fmt: skip
    session.add(record)
    return record


def _quarantine(
    session: Session, filing: Filing, problems: list[str] | tuple[str, ...], *, at: datetime
) -> str:
    """何も入れずに、検疫として記録する（取れたときの株式数の記録も書かない）。

    この提出の分析の行も入らないので、会社の分析の状態を failed にする（次の会社ごとの埋めで取り直す。裁定 7）。
    """
    _add_record(session, filing, QUARANTINED, at=at, reason=_reason_text(problems))
    _mark_analysis_failed(session, filing.cik, at=at)
    session.commit()
    logger.warning("提出を検疫にしました: cik=%d accn=%s", filing.cik, filing.accn)
    return QUARANTINED


def ingest_filing(session: Session, filing: Filing, *, fetch: Fetch, now: Now) -> str:
    """提出 1 件を取り込み、`sec_daily_filings` に記録して `status` を返す。

    順: ①記録のある accn は、その状態を返すだけ ②FSDS が入れた提出メタがあれば `present`（取らない。判断 22）
    ③companyfacts を取る（404 は `no_facts`）④変換して検査（`problems` があれば `quarantined`）
    ⑤submissions を取る（読めなければ `quarantined`）⑥**1 つの保存点の中で**、提出メタ・財務の行・株式数を入れる
    （その accn の提出メタが無い・値の食い違い〔conflicts〕があれば、保存点まで戻して `quarantined`）⑦`ingested`。
    どの結果でも、記録の 1 行と（取れたときは）株式数の記録を、同じトランザクションで書く。
    """
    accn = filing.accn
    recorded = session.get(SecDailyFiling, accn)
    if recorded is not None:
        return recorded.status
    at = now()

    if _has_fsds_meta(session, accn):
        _add_record(session, filing, PRESENT, at=at)
        session.commit()
        return PRESENT

    # ここまで DB を書かない。取得の失敗（404 以外）はそのまま外へ出し、記録を残さない（次の回でやり直す）
    try:
        body = fetch(COMPANYFACTS_URL.format(cik=filing.cik))
    except FetchError as exc:
        if exc.status != 404:
            raise
        # companyfacts 自体が無い会社（新規上場直後など）。この提出は取り込まず、同じ accn は取り直さない
        _add_record(session, filing, NO_FACTS, at=at, reason="companyfacts が 404")
        _set_shares_state(session, filing.cik, SHARES_NOT_FOUND, failures=0, tried_at=at)
        session.commit()
        return NO_FACTS
    try:
        companyfacts = json.loads(body)
    except ValueError:
        return _quarantine(session, filing, ["companyfacts が JSON として読めない"], at=at)

    converted = facts_for_filing(companyfacts, cik=filing.cik, accn=accn, filed=filing.filed)
    if converted.problems:
        return _quarantine(session, filing, converted.problems, at=at)
    # 分析の材料（判断 6）。この側の問題は、対象の取り込みを止めない（入れずに、会社の状態を failed にする）
    analysis = analysis_facts_for_filing(companyfacts, cik=filing.cik, accn=accn)
    if not converted.facts:
        # companyfacts はあるが、この提出の対象の行が無い。会社の株式数は値として入れる。
        # 分析の材料は、この提出に在れば入れる（SIC は submissions を取る `ingested` の経路だけ）
        record = _add_record(session, filing, NO_FACTS, at=at, reason="対象の行が無い")
        _store_shares(session, filing.cik, converted.shares, at=at)
        analysis_problem = _store_analysis(session, filing, analysis, at=at)
        if analysis_problem is not None:
            record.reason = _join_reason(record.reason, analysis_problem)
        session.commit()
        return NO_FACTS

    try:
        payload = fetch(submissions_url(filing.cik))
    except FetchError as exc:
        if exc.status != 404:
            raise
        return _quarantine(session, filing, ["submissions が 404"], at=at)
    try:
        target = find_filing(payload, accn)
    except SubmissionsFormatError as exc:
        return _quarantine(session, filing, [f"submissions を読めない: {exc.message}"], at=at)

    listing = json.loads(payload)  # `find_filing` が通ったので JSON として読める
    documents = documents_from_submissions(listing, cik=filing.cik)
    return _store(
        session, filing, converted.facts, converted.shares, target, analysis, parse_sic(listing), documents,
        at=at,
    )  # fmt: skip


def _join_reason(*parts: str) -> str:
    return "；".join(part for part in parts if part)[:_REASON_LIMIT]


def _mark_analysis_failed(session: Session, cik: int, *, at: datetime) -> None:
    """その会社の分析の状態を `failed` にする（行が無ければ作る。`gave_up` も戻す）。

    `failures` は増やさない（会社ごとの埋め〔`fill_analysis`〕の失敗の回数だけを数える）。次の埋めが会社ごと取り直す。
    8-K がそろっている最初の日も空に戻す（埋め直すときに入れ直す）。
    """
    row = session.get(SecAnalysisState, cik)
    if row is None:
        session.add(SecAnalysisState(cik=cik, status=ANALYSIS_FAILED, failures=0, tried_at=at, rows=0))
    else:
        row.status = ANALYSIS_FAILED
        row.tried_at = at
        row.filings_8k_from = None


def _set_sic(session: Session, cik: int, sic: int | None, *, at: datetime) -> None:
    row = session.get(SecCompanyInfo, cik)
    if row is None:
        session.add(SecCompanyInfo(cik=cik, sic=sic, updated_at=at))
    else:
        row.sic = sic
        row.updated_at = at


def _store_analysis(
    session: Session, filing: Filing, analysis: AnalysisConverted, *, at: datetime
) -> str | None:
    """分析の材料の行を入れる。問題があれば入れずに、会社の状態を `failed` にして、理由の文を返す。commit はしない。

    問題は、変換の `problems` と、同じ鍵で値が違う既存の行（`conflicts`）。行は自分の保存点の中で入れ、
    食い違いがあれば保存点まで戻す（対象の行・提出メタ・株式数には響かせない）。
    """
    problems = list(analysis.problems)
    if not problems and analysis.rows:
        try:
            # 取引を始めてから保存点を作る（`_store` の同じ注意）
            session.flush()
            savepoint = session.begin_nested()
            added = add_analysis_facts(session, analysis.rows, now=at, commit=False)
            if added.conflicts:
                first = added.conflicts[0]
                problems.append(
                    f"分析の行に、同じ鍵で値が違う既存の行が {len(added.conflicts)} 件ある"
                    f"（例: {first.tag} 期末 {first.end}）"
                )
                savepoint.rollback()
            else:
                savepoint.commit()
        except BaseException:
            session.rollback()
            raise
    if not problems:
        return None
    _mark_analysis_failed(session, filing.cik, at=at)
    logger.warning("分析の材料を入れませんでした: cik=%d accn=%s（%d 件）", filing.cik, filing.accn, len(problems))
    return _join_reason(f"分析の材料を入れなかった（問題 {len(problems)} 件）：{_reason_text(problems)}")


def _store(
    session: Session,
    filing: Filing,
    facts: tuple[FactInput, ...],
    shares: tuple[SharesRow, ...],
    target: ParsedFiling | None,
    analysis: AnalysisConverted,
    sic: int | None,
    documents: tuple[ReportDocument, ...],
    *,
    at: datetime,
) -> str:
    """提出メタ・財務の行・株式数を 1 つの保存点の中で入れる。検査に落ちたら保存点まで戻して検疫にする。

    検疫にならなければ、同じトランザクションの中で SIC・書類の本体の名前・分析の材料も入れる（判断 6・7。
    分析の側の問題は検疫にせず、その提出の分析の行を入れずに会社の状態を `failed` にする）。
    """
    record = _add_record(session, filing, INGESTED, at=at)
    problem: str | None = None
    meta: SubmissionMeta | None = None
    try:
        # 記録の行を先に書いて取引を始める（pysqlite は SAVEPOINT で取引を始めると、保存点を解放した
        # 時点で確定してしまう。記録の行と同じトランザクションにするため）
        session.flush()
        savepoint = session.begin_nested()
        if target is not None:
            merge_filing_without_commit(session, filing.cik, target)
        added = add_facts(session, facts, now=at, commit=False)
        if shares:
            _insert_rows(session, filing.cik, shares, fetched_at=at)
        meta = session.scalars(
            select(SubmissionMeta).where(
                SubmissionMeta.cik == filing.cik, SubmissionMeta.accn == filing.accn
            )
        ).first()
        if meta is None:
            problem = "この提出の提出メタが無い（submissions の filings.recent に載っていない）"
        elif added.conflicts:
            first = added.conflicts[0]
            problem = (
                f"財務の行に、同じ鍵で値が違う既存の行が {len(added.conflicts)} 件ある"
                f"（例: {first.tag} 期末 {first.end}）"
            )
        if problem is None:
            savepoint.commit()
        else:
            savepoint.rollback()
    except BaseException:
        session.rollback()
        raise

    if problem is not None or meta is None:
        record.status = QUARANTINED
        record.reason = _reason_text([problem or "提出メタが無い"])
        # この提出の分析の行は入れないので、会社の状態を failed にする（`_quarantine` と同じ。裁定 7）
        _mark_analysis_failed(session, filing.cik, at=at)
        session.commit()
        logger.warning("提出を検疫にしました: cik=%d accn=%s", filing.cik, filing.accn)
        return QUARANTINED
    record.accepted = meta.acceptance_datetime
    _set_shares_state(
        session, filing.cik, SHARES_OK if shares else SHARES_NO_VALUE, failures=0, tried_at=at
    )
    _set_sic(session, filing.cik, sic, at=at)
    store_documents(session, documents)
    analysis_problem = _store_analysis(session, filing, analysis, at=at)
    if analysis_problem is not None:
        record.reason = analysis_problem
    session.commit()
    return INGESTED


# ---------------------------------------------------------------------------
# 追いつき
# ---------------------------------------------------------------------------


def business_days_behind(done: date, target: date) -> int:
    """`done` の翌日から `target` までの、EDGAR が開いている日の数。"""
    days = (done + timedelta(days=n) for n in range(1, (target - done).days + 1))
    return sum(1 for day in days if day.weekday() < 5 and not is_edgar_closed(day))


def catch_up(
    session: Session,
    *,
    through: date,
    max_days: int = 10,
    fetch: Fetch,
    now: Now,
) -> CatchUp:
    """`sec_daily_state.through` の翌日から `through` までの平日を、古い順に取り込む。

    - 1 日が全部済んでから `through` を進める（途中で失敗したらその日は進めず、例外のまま外へ出す）。
      済んだ提出は `sec_daily_filings` にあるので、やり直しても二重に入らない
    - その日の full-index がまだ出ていなければ（`filings_for_day` が None）、その日で止まる（失敗にしない）
    - EDGAR の休みの日（`holidays.is_edgar_closed`）は、土日と同じに飛ばす。提出が無く、次の営業日の夜まで
      full-index に出ないので、待つとその間は株価と公開データが更新されない
    - 1 回に処理する営業日は `max_days` まで（土日と休みの日は数えない）
    - 全部済んだら、土日か休みの日で終わる目標でも `through` を目標の日まで進める
    - `sec_daily_state` に行が無ければ `SecDailyError`（どこから取るかを推測しない）
    """
    state = session.scalars(select(SecDailyState).order_by(SecDailyState.id).limit(1)).first()
    if state is None:
        raise SecDailyError(
            "sec_through が未設定です（sec_daily_state に行がありません。種の道具で入れてください）"
        )
    indexes: dict[tuple[int, int], FullIndex] = {}
    listed_ciks = _non_etf_ciks(session)  # 8-K を入れる会社
    days = 0
    filings_done = 0
    statuses: Counter[str] = Counter()
    stopped: str | None = None

    day = state.through + timedelta(days=1)
    while day <= through:
        if day.weekday() >= 5 or is_edgar_closed(day):
            day += timedelta(days=1)
            continue
        if days >= max_days:
            stopped = STOPPED_MAX_DAYS
            break
        quarter = quarter_of(day)
        if quarter not in indexes:
            indexes[quarter] = fetch_quarter_index(*quarter, fetch)
        listed = filings_for_day(indexes[quarter], day)
        if listed is None:
            stopped = STOPPED_UNPUBLISHED
            break
        seen: set[str] = set()
        # 共同提出者の行は同じ accn が別の CIK で並ぶ。最初の 1 件だけ処理する
        for filing in sorted(listed, key=lambda f: (f.cik, f.accn)):
            if filing.accn in seen:
                continue
            seen.add(filing.accn)
            statuses[ingest_filing(session, filing, fetch=fetch, now=now)] += 1
            filings_done += 1
        # 8-K は、その日の提出が全部済んでから入れ、`through` と同じ commit にする
        eight_k = rows_from_index(indexes[quarter], day, ciks=listed_ciks)
        store_8k(session, eight_k, today=now().date())
        state.through = day
        session.commit()
        days += 1
        day += timedelta(days=1)

    if stopped is None and through > state.through:
        state.through = through
        session.commit()
    return CatchUp(
        days=days, filings=filings_done, statuses=statuses, through=state.through, stopped=stopped
    )


# ---------------------------------------------------------------------------
# 発行済株式数
# ---------------------------------------------------------------------------


def _eligible_ciks(session: Session) -> list[int]:
    """適格な銘柄（`securities.eligibility = 'eligible'` で CIK がある）の CIK（昇順・重複なし）。

    `cli._eligible_ciks`（提出メタの取り込みの対象）と同じ条件。
    """
    rows = session.scalars(
        select(Security.cik)
        .where(Security.eligibility == "eligible", Security.cik.is_not(None))
        .distinct()
    )
    return sorted(cik for cik in rows if cik is not None)


def _non_etf_ciks(session: Session) -> set[int]:
    """CIK があり ETF でない銘柄の CIK（適格でない銘柄も持ちうるので含める。`company_materials` の対象と同じ）。"""
    rows = session.scalars(
        select(Security.cik).where(Security.is_etf.is_(False), Security.cik.is_not(None))
    )
    return {cik for cik in rows if cik is not None}


def _shares_states(session: Session) -> dict[int, SecSharesState]:
    return {row.cik: row for row in session.scalars(select(SecSharesState))}


def fill_shares(
    session: Session, *, fetch: Fetch, now: Now, budget_seconds: float | None = None
) -> FillShares:
    """適格な銘柄のうち、記録の無い会社と failed の会社の発行済株式数を取る（1 社ごとに commit する）。

    続けて 3 回失敗した会社は gave_up にして、ここでは取らない（その会社の次の提出の取り込みで取り直す）。
    404 は not_found、株式数のタグが無ければ no_value（どちらも失敗ではない）。

    `budget_seconds` があれば、始めてから（`now()` で数える）その秒数を過ぎた後は、新しい会社に手を付けずに返す
    （取っている 1 社は終える）。取る順は CIK の昇順で毎回同じ。止まるまでの結果は 1 社ごとの commit で
    残っているので、次の呼び出しは続きから取る。上限なし（None）は全部取る。
    """
    started = now()
    states = _shares_states(session)
    targets = [
        cik
        for cik in _eligible_ciks(session)
        if cik not in states or states[cik].status == SHARES_FAILED
    ]
    statuses: Counter[str] = Counter()
    inserted_rows = 0
    remaining = 0
    for index, cik in enumerate(targets):
        at = now()
        if budget_seconds is not None and (at - started).total_seconds() >= budget_seconds:
            remaining = len(targets) - index
            break
        previous = states.get(cik)
        failures = previous.failures if previous is not None else 0
        try:
            shares = parse_shares(json.loads(fetch(COMPANYFACTS_URL.format(cik=cik))))
        except FetchError as exc:
            if exc.status == 404:
                status = SHARES_NOT_FOUND
                _set_shares_state(session, cik, status, failures=0, tried_at=at)
            else:
                status = _record_failure(session, cik, failures + 1, at=at, error=exc)
        except ValueError as exc:  # JSON として読めない・株式数の行が読めない
            status = _record_failure(session, cik, failures + 1, at=at, error=exc)
        else:
            status, inserted = _store_shares(session, cik, shares, at=at)
            inserted_rows += inserted
        session.commit()
        statuses[status] += 1
    return FillShares(
        targets=len(targets),
        inserted_rows=inserted_rows,
        statuses=statuses,
        stopped_by_budget=remaining > 0,
        remaining=remaining,
    )


def _record_failure(
    session: Session, cik: int, failures: int, *, at: datetime, error: Exception
) -> str:
    status = SHARES_GAVE_UP if failures >= MAX_SHARES_FAILURES else SHARES_FAILED
    _set_shares_state(session, cik, status, failures=failures, tried_at=at)
    logger.warning(
        "発行済株式数を取れませんでした: cik=%d（%d 回目）%s", cik, failures, type(error).__name__
    )
    return status


def shares_ready(session: Session) -> bool:
    """適格な銘柄の全部に、株式数の記録があり、failed が無いか（判断 8。偽なら、その回は公開しない）。

    gave_up はその会社の次の提出まで待つので、ここでは止めない。
    """
    states = _shares_states(session)
    return all(
        cik in states and states[cik].status != SHARES_FAILED for cik in _eligible_ciks(session)
    )
