"""持っていない銘柄の「見送った」と、その取り消し（`/candidates/{ticker}/pass`）。
「決算の資料」「仮説」「AI 解説」を開くのを兼ねた候補の登録（`/candidates/{ticker}/register`）。

画面（GET）は `/holdings/{ticker}` の分岐（`src/routes/holdings.py` の `candidate_page`）。
"""

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session

from src.ai.facts import is_etf
from src.analysis.segments import Segment
from src.domain.labels import SEGMENT_LABEL
from src.domain.types import InstrumentStatus, SecurityKind
from src.market.candidate_list import load_candidate
from src.market.us_market_calendar import expected_bar_date
from src.routes.common import _instrument_by_ticker
from src.routes.holdings import candidate_page, today_new_york
from src.storage.candidate_passes_repo import delete_pass, passes_for, record_pass
from src.storage.deps import get_db_session
from src.storage.instruments_repo import create_instrument
from src.storage.settings_repo import load_settings
from src.view.candidate_detail import PASSABLE_STATES, register_segment

router = APIRouter()

# 登録の後に移れる画面
_NEXT_PAGES = ("filings", "thesis", "prompt")


def _form_segment(raw: str) -> Segment | None:
    """押したボタンの枠。ボタンが枠を渡していなければ None、知らない値は 400。"""
    if not raw:
        return None
    try:
        return Segment(raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="枠の指定が読めません") from exc


@router.post("/candidates/{ticker}/register")
async def candidate_register(
    request: Request, ticker: str, session: Session = Depends(get_db_session)
) -> Response:
    """登録の無い個別株を候補に足して、`next` の画面へ移る。登録済みなら、枠も変えずに移るだけ。"""
    ticker = ticker.upper()
    form = await request.form()
    next_page = str(form.get("next", ""))
    if next_page not in _NEXT_PAGES:
        raise HTTPException(status_code=400, detail="移る先の指定が読めません")
    segment = _form_segment(str(form.get("segment", "")))
    url = f"/holdings/{ticker}/{next_page}"
    instrument = _instrument_by_ticker(session, ticker)
    if instrument is not None:
        if is_etf(session, instrument):
            raise HTTPException(status_code=404, detail="ETF は対象外です")
        return RedirectResponse(url=url, status_code=303)
    found = load_candidate(
        session, ticker, today=today_new_york(), risk_days=load_settings(session).earnings_risk_days
    )
    if found is None or found.is_etf:
        raise HTTPException(status_code=404, detail="その銘柄はありません")
    create_instrument(
        session,
        ticker=ticker,
        name=found.name,
        kind=SecurityKind.STOCK,
        segment=segment or register_segment(found),
        status=InstrumentStatus.CANDIDATE,
    )
    return RedirectResponse(url=f"{url}?registered=1", status_code=303)


@router.post("/candidates/{ticker}/pass")
async def pass_save(
    request: Request, ticker: str, session: Session = Depends(get_db_session)
) -> Response:
    """見送りを残す。条件の状態は画面から受け取らず、今の候補の一式と会社の材料から作る。"""
    ticker = ticker.upper()
    form = await request.form()
    try:
        segment = Segment(str(form.get("segment", "")))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="その枠はありません") from exc
    instrument = _instrument_by_ticker(session, ticker)
    today = today_new_york()
    found = load_candidate(
        session, ticker, today=today, risk_days=load_settings(session).earnings_risk_days
    )
    if found is None or (instrument is not None and instrument.status is InstrumentStatus.HOLDING):
        raise HTTPException(status_code=404, detail="その銘柄はありません")
    item = next((s for s in found.segments if s.segment is segment), None)
    if item is None or item.state not in PASSABLE_STATES:
        return candidate_page(
            request,
            session,
            ticker,
            error=f"{SEGMENT_LABEL[segment]} の条件がそろっていないので、見送りは記録していません",
            status_code=400,
        )
    now = datetime.now(UTC)
    record_pass(
        session,
        ticker=ticker,
        segment=segment,
        passed_on=today,
        conditions=item.checks,
        # core は一式の取引日が無いので、確定しているはずの最新の取引日
        candidates_as_of=item.trade_date or expected_bar_date(now),
        rules_version=item.rules_version,
        now=now,
    )
    return RedirectResponse(url=f"/screening?segment={segment.value}", status_code=303)


@router.post("/candidates/{ticker}/pass/{pass_id}/undo")
def pass_undo(
    ticker: str, pass_id: int, session: Session = Depends(get_db_session)
) -> RedirectResponse:
    ticker = ticker.upper()
    if all(p.id != pass_id for p in passes_for(session, ticker)):
        raise HTTPException(status_code=404, detail="その見送りはありません")
    delete_pass(session, pass_id)
    return RedirectResponse(url=f"/holdings/{ticker}", status_code=303)
