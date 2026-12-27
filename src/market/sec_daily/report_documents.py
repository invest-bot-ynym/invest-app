"""10-K・10-Q の本体のファイル名（作り直し③ B 部 Task 1）。

毎日の取り込みと会社ごとの埋めが、取った submissions の一覧から `sec_report_documents` に入れる
（会社ごと・様式ごとに最新の 1 行）。画面は、ここの関数で書類の URL を作る。

⚠ accn とファイル名は、形を確かめてから DB に入れる（URL の一部になる）。
⚠ 一覧が読めなくても例外にしない（財務の取り込みを止めない）。
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date

from sqlalchemy.orm import Session

from src.market.sec_daily.filings_8k import _ACCN_RE
from src.storage.models import SecReportDocument

# 様式はこの 2 つちょうど（`10-Q/A` などは入れない）
_FORMS = ("10-K", "10-Q")
_DOCUMENT_RE = re.compile(r"[A-Za-z0-9._-]{1,200}\.html?")
_ARCHIVES = "https://www.sec.gov/Archives/edgar/data"


@dataclass(frozen=True)
class ReportDocument:
    """10-K か 10-Q の提出 1 件の本体。`period_end` は対象の期末（分からなければ None）。"""

    cik: int
    form: str
    accn: str
    filed: date
    period_end: date | None
    document: str


def _to_date(text: object) -> date | None:
    if not isinstance(text, str):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def documents_from_submissions(payload: object, *, cik: int) -> tuple[ReportDocument, ...]:
    """submissions の応答（読んだ後の辞書）の `filings.recent` から、10-K と 10-Q の最新の 1 件ずつを作る。

    最新は提出日がいちばん新しいもの（同じ日なら accn の大きいほう）。accn・提出日・ファイル名が読めない行は
    飛ばす。必須の列が無い・長さが違うときは空（例外にしない）。
    """
    filings = payload.get("filings") if isinstance(payload, dict) else None
    recent = filings.get("recent") if isinstance(filings, dict) else None
    if not isinstance(recent, dict):
        return ()
    columns = [recent.get(name) for name in ("accessionNumber", "form", "filingDate", "primaryDocument")]
    accns, forms, filed_texts, documents = columns
    if not (
        isinstance(accns, list)
        and isinstance(forms, list)
        and isinstance(filed_texts, list)
        and isinstance(documents, list)
        and len(accns) == len(forms) == len(filed_texts) == len(documents)
    ):
        return ()
    reports = recent.get("reportDate")
    if not isinstance(reports, list) or len(reports) != len(accns):
        reports = [None] * len(accns)

    latest: dict[str, ReportDocument] = {}
    for accn, form, filed_text, report, document in zip(
        accns, forms, filed_texts, reports, documents, strict=True
    ):
        filed = _to_date(filed_text)
        if form not in _FORMS or filed is None:
            continue
        if not isinstance(accn, str) or _ACCN_RE.fullmatch(accn) is None:
            continue
        if not isinstance(document, str) or _DOCUMENT_RE.fullmatch(document) is None:
            continue
        kept = latest.get(form)
        if kept is None or (filed, accn) > (kept.filed, kept.accn):
            latest[form] = ReportDocument(cik, form, accn, filed, _to_date(report), document)
    return tuple(latest[form] for form in _FORMS if form in latest)


def store_documents(session: Session, rows: Iterable[ReportDocument]) -> int:
    """本体の名前を入れて、足した行と中身が変わった行の数を返す。commit はしない（flush まで）。

    同じ（CIK, 様式）の行があれば、提出日が新しいか同じときだけ替える。
    """
    count = 0
    for row in rows:
        stored = session.get(SecReportDocument, (row.cik, row.form))
        if stored is None:
            session.add(
                SecReportDocument(
                    cik=row.cik, form=row.form, accn=row.accn, filed=row.filed,
                    period_end=row.period_end, document=row.document,
                )
            )  # fmt: skip
        elif row.filed >= stored.filed and (row.accn, row.filed, row.period_end, row.document) != (
            stored.accn, stored.filed, stored.period_end, stored.document
        ):  # fmt: skip
            stored.accn, stored.filed = row.accn, row.filed
            stored.period_end, stored.document = row.period_end, row.document
        else:
            continue
        session.flush()
        count += 1
    return count


def _folder(cik: int, accn: str) -> str:
    return f"{_ARCHIVES}/{cik}/{accn.replace('-', '')}"


def document_url(cik: int, accn: str, document: str) -> str:
    """本体（`.htm`）の URL。"""
    return f"{_folder(cik, accn)}/{document}"


def full_text_url(cik: int, accn: str) -> str:
    """提出の全文（`.txt`。添付を含む）の URL。"""
    return f"{_folder(cik, accn)}/{accn}.txt"


def index_url(cik: int, accn: str) -> str:
    """提出の書類の一覧の頁の URL（`view/holding_detail.py` の `filing_views` と同じ）。"""
    return f"{_folder(cik, accn)}/{accn}-index.htm"
