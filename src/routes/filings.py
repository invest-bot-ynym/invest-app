"""「資料を読む」の画面と、資料メモの保存・切り替え・削除。持っている銘柄にも候補にも使う。"""

import re
from datetime import UTC, date, datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from src.ai.answer_parser import normalize_answer_text
from src.ai.facts import is_etf
from src.ai.filing_questions import is_not_an_answer, question_label
from src.ai.private_words import private_hits
from src.domain.types import InstrumentStatus
from src.market.filing_documents import FilingDocument, documents_for
from src.market.holding_materials import is_filings_unread
from src.market.sec_daily.filings_8k import _ACCN_RE
from src.market.sec_daily.report_documents import full_text_url, index_url
from src.routes.common import _instrument_by_ticker, templates
from src.routes.holdings import today_new_york
from src.storage.deps import get_db_session
from src.storage.filing_memos_repo import (
    add_memo,
    delete_memo,
    memos_for,
    private_values,
    prompt_memos,
    set_use,
)
from src.storage.instruments_repo import StoredInstrument
from src.storage.securities_repo import cik_for_symbol
from src.view.filings_page import (
    EMPTY_ERROR,
    MEMO_MAX,
    NOT_ANSWER_ERROR,
    PLACE_ERROR,
    PLACE_MAX,
    RejectedMemo,
    build_filings_page,
    private_text,
    too_long_text,
)

router = APIRouter()

_UNREGISTERED = "登録していない銘柄です"
_FORMS = ("10-K", "10-Q", "8-K", "8-K/A")
_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def _registered(session: Session, ticker: str) -> StoredInstrument:
    instrument = _instrument_by_ticker(session, ticker)
    if instrument is None:
        raise HTTPException(status_code=404, detail=_UNREGISTERED)
    return instrument


def _writable(session: Session, ticker: str) -> StoredInstrument:
    """書き込める銘柄（登録してある個別株）。"""
    instrument = _registered(session, ticker)
    if is_etf(session, instrument):
        raise HTTPException(status_code=400, detail="ETF には資料メモを残せません")
    return instrument


def _documents(
    session: Session, ticker: str, rejected: RejectedMemo | None
) -> tuple[FilingDocument, ...]:
    cik = cik_for_symbol(session, ticker)
    if cik is None:
        return ()
    documents = documents_for(session, cik, today=today_new_york())
    if rejected is None or any(d.accn == rejected.accn for d in documents):
        return documents
    # 画面を開いた後に一覧から外れた書類（新しい 10-Q に替わったなど）。入力の欄を残すために足す
    url = full_text_url if rejected.form.startswith("8-K") else index_url
    kept = FilingDocument(
        rejected.form, rejected.filed, rejected.accn, None,
        url(cik, rejected.accn), index_url(cik, rejected.accn),
    )  # fmt: skip
    return (*documents, kept)


def _page(
    request: Request,
    session: Session,
    instrument: StoredInstrument,
    *,
    doc: str | None = None,
    rejected: RejectedMemo | None = None,
    registered: bool = False,
    status_code: int = 200,
) -> HTMLResponse:
    etf = is_etf(session, instrument)
    cik = None if etf else cik_for_symbol(session, instrument.ticker)
    return templates.TemplateResponse(
        request=request,
        name="filings.html",
        context={
            "view": build_filings_page(
                ticker=instrument.ticker,
                name=instrument.name,
                is_holding=instrument.status is InstrumentStatus.HOLDING,
                is_etf=etf,
                segment=instrument.segment,
                documents=() if etf else _documents(session, instrument.ticker, rejected),
                memos=memos_for(session, instrument.id),
                prompt_memo_ids={memo.id for memo in prompt_memos(session, instrument.id)},
                doc=doc,
                rejected=rejected,
                registered=registered,
                is_filings_unread=cik is not None and is_filings_unread(cik),
            )
        },
        status_code=status_code,
    )


@router.get("/holdings/{ticker}/filings", response_class=HTMLResponse)
def filings(
    request: Request,
    ticker: str,
    doc: str | None = None,
    registered: str | None = None,
    session: Session = Depends(get_db_session),
) -> HTMLResponse:
    return _page(
        request, session, _registered(session, ticker), doc=doc, registered=registered == "1"
    )


def _filed_date(text: str) -> date | None:
    if _DATE_RE.fullmatch(text) is None:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _error(session: Session, instrument: StoredInstrument, memo_text: str, place: str) -> str | None:
    """保存しない理由。保存してよければ None。"""
    if not memo_text:
        return EMPTY_ERROR
    if is_not_an_answer(memo_text):
        return NOT_ANSWER_ERROR
    if len(memo_text) > MEMO_MAX:
        return too_long_text(len(memo_text))
    if len(place) > PLACE_MAX:
        return PLACE_ERROR
    hits = private_hits(memo_text, private_values(session, instrument))
    return private_text(hits) if hits else None


@router.post("/holdings/{ticker}/filings/memos")
async def filing_memo_save(
    request: Request, ticker: str, session: Session = Depends(get_db_session)
) -> Response:
    """資料メモの保存。保存しないときは 400 で同じ画面を出し、入力を残す。"""
    instrument = _writable(session, ticker)
    form = await request.form()
    filing_form = str(form.get("form", ""))
    filed = _filed_date(str(form.get("filed", "")))
    accn = str(form.get("accn", ""))
    question_key = str(form.get("question_key", ""))
    if (
        filing_form not in _FORMS
        or filed is None
        or _ACCN_RE.fullmatch(accn) is None
        or question_label(question_key) is None
    ):
        raise HTTPException(status_code=400, detail="保存する書類の指定が読めません")

    memo_text = normalize_answer_text(str(form.get("memo_text", "")))
    place = normalize_answer_text(str(form.get("place", "")))
    error = _error(session, instrument, memo_text, place)
    if error is not None:
        rejected = RejectedMemo(filing_form, filed, accn, question_key, memo_text, place, error)
        return _page(request, session, instrument, doc=accn, rejected=rejected, status_code=400)
    same = (accn, question_key, memo_text)
    if all((m.accn, m.question_key, m.memo_text) != same for m in memos_for(session, instrument.id)):
        # 同じ答えをもう一度押したときは、足さずに「保存済み」の表示へ戻す
        add_memo(
            session,
            instrument,
            form=filing_form,
            filed=filed,
            accn=accn,
            question_key=question_key,
            memo_text=memo_text,
            place=place or None,
            now=datetime.now(UTC).replace(tzinfo=None),
        )
    return RedirectResponse(
        url=f"/holdings/{ticker}/filings?doc={accn}#question-{question_key}", status_code=303
    )


def _own_memo_id(session: Session, ticker: str, memo_id: int) -> None:
    """その銘柄のメモでなければ 404。"""
    instrument = _writable(session, ticker)
    if all(memo.id != memo_id for memo in memos_for(session, instrument.id)):
        raise HTTPException(status_code=404)


@router.post("/holdings/{ticker}/filings/memos/{memo_id}/use")
async def filing_memo_use(
    request: Request, ticker: str, memo_id: int, session: Session = Depends(get_db_session)
) -> Response:
    _own_memo_id(session, ticker, memo_id)
    use = str((await request.form()).get("use", ""))
    if use not in ("1", "0"):
        raise HTTPException(status_code=400, detail="切り替えの指定が読めません")
    set_use(session, memo_id, use == "1")
    return RedirectResponse(url=f"/holdings/{ticker}/filings#memos", status_code=303)


@router.post("/holdings/{ticker}/filings/memos/{memo_id}/delete")
def filing_memo_delete(
    ticker: str, memo_id: int, session: Session = Depends(get_db_session)
) -> Response:
    _own_memo_id(session, ticker, memo_id)
    delete_memo(session, memo_id)
    return RedirectResponse(url=f"/holdings/{ticker}/filings#memos", status_code=303)
