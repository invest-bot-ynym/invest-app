"""「資料を読む」に出す書類の一覧（作り直し③ B 部。設計 10 章）。公開データを読むだけ。

並びは 10-K → 10-Q（在るもの。`sec_report_documents`）→ 直近の 8-K（`sec_8k_filings`。新しい順）。
"""

from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.market.sec_daily.filings_8k import KEEP_DAYS
from src.market.sec_daily.report_documents import document_url, full_text_url, index_url
from src.storage.models import Sec8kFiling, SecReportDocument

_REPORT_FORMS = ("10-K", "10-Q")


@dataclass(frozen=True)
class FilingDocument:
    """書類 1 件。`items` は 8-K の項目の番号（10-K・10-Q と、分からない 8-K は None）。"""

    form: str
    filed: date
    accn: str
    items: str | None
    source_url: str  # Gemini Notebook に入れる URL
    index_url: str  # 書類の一覧の頁


def documents_for(session: Session, cik: int, *, today: date) -> tuple[FilingDocument, ...]:
    """10-K・10-Q と、`today` から `KEEP_DAYS` 日前までの 8-K（同じ日は番号の大きい順）。"""
    reports = {
        row.form: row
        for row in session.scalars(select(SecReportDocument).where(SecReportDocument.cik == cik))
    }
    documents = [
        FilingDocument(
            form, row.filed, row.accn, None,
            document_url(cik, row.accn, row.document), index_url(cik, row.accn),
        )  # fmt: skip
        for form in _REPORT_FORMS
        if (row := reports.get(form)) is not None
    ]
    current = session.scalars(
        select(Sec8kFiling)
        .where(Sec8kFiling.cik == cik, Sec8kFiling.filed >= today - timedelta(days=KEEP_DAYS))
        .order_by(Sec8kFiling.filed.desc(), Sec8kFiling.accn.desc())
    )
    documents += [
        FilingDocument(
            row.form, row.filed, row.accn, row.items,
            full_text_url(cik, row.accn), index_url(cik, row.accn),
        )  # fmt: skip
        for row in current
    ]
    return tuple(documents)
