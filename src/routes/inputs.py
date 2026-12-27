"""銘柄ごとの「入力」の画面（`/holdings/{ticker}/input`）と、次の決算日の入力。"""

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from src.domain.clock import today_jst
from src.domain.types import InstrumentStatus
from src.routes.common import _instrument_by_ticker, templates
from src.storage import positions_repo
from src.storage.deps import get_db_session
from src.storage.earnings_dates_repo import add_earnings_date, latest_earnings_date
from src.storage.input_facts import asks_earnings, load_input_facts
from src.storage.instruments_repo import StoredInstrument
from src.view.earnings_form import build_earnings_form
from src.view.inputs import NOTICE_TEXTS, build_input_page, input_path

router = APIRouter()


def _registered_or_404(session: Session, ticker: str) -> StoredInstrument:
    stored = _instrument_by_ticker(session, ticker)
    if stored is None:
        raise HTTPException(status_code=404, detail="その銘柄は登録していません")
    return stored


def _segment_changed_on(session: Session, stored: StoredInstrument) -> date | None:
    """取り消せる枠の変更の日。保有の今の回の、いちばん新しい変更だけ。"""
    if stored.status is not InstrumentStatus.HOLDING:
        return None
    change = positions_repo.latest_segment_change(session, stored.ticker, stored.position_no)
    if change is None or change.to_segment != stored.segment.value:
        return None
    return change.changed_on


@router.get("/holdings/{ticker}/input", response_class=HTMLResponse)
def input_page(
    request: Request, ticker: str, session: Session = Depends(get_db_session)
) -> HTMLResponse:
    stored = _registered_or_404(session, ticker.upper())
    trade = None
    if stored.status is not InstrumentStatus.HOLDING:
        trade = positions_repo.undoable_trade(session, stored)
    notice = next((key for key in NOTICE_TEXTS if request.query_params.get(key) == "1"), None)
    view = build_input_page(
        stored,
        load_input_facts(session, stored),
        today=today_jst(),
        segment_changed_on=_segment_changed_on(session, stored),
        sold_position=None if trade is None else trade.position_no,
        notice=notice,
    )
    return templates.TemplateResponse(
        request=request, name="input_page.html", context={"view": view}
    )


# ---- 次の決算日 ----


def _earnings_target(session: Session, ticker: str) -> StoredInstrument:
    stored = _instrument_by_ticker(session, ticker)
    if stored is None or not asks_earnings(stored):
        raise HTTPException(status_code=404, detail="対象の銘柄がありません")
    return stored


def _earnings_page(
    request: Request, session: Session, stored: StoredInstrument, *, error: str | None = None
) -> HTMLResponse:
    view = build_earnings_form(
        stored,
        saved=latest_earnings_date(session, stored.id),
        today=today_jst(),
        error=error,
    )
    return templates.TemplateResponse(
        request=request,
        name="earnings_form.html",
        context={"view": view},
        status_code=200 if error is None else 400,
    )


@router.get("/holdings/{ticker}/earnings", response_class=HTMLResponse)
def earnings_form(
    request: Request, ticker: str, session: Session = Depends(get_db_session)
) -> HTMLResponse:
    return _earnings_page(request, session, _earnings_target(session, ticker.upper()))


@router.post("/holdings/{ticker}/earnings")
async def earnings_save(
    request: Request, ticker: str, session: Session = Depends(get_db_session)
) -> Response:
    """次の決算日の手入力（設計 9-6章）。更新・削除はしない追記のみ（earnings_dates_repo）。

    対象は rotation の保有だけ（それ以外・未登録は 404）。日付として読めなければ保存せず、
    同じ画面を誤りつきで描き直す（400）。読めれば追記して、入力の画面へ戻す（303。PRG）。
    """
    stored = _earnings_target(session, ticker)
    form = await request.form()
    raw = str(form.get("earnings_date", "")).strip()
    try:
        earnings_date = date.fromisoformat(raw)
    except ValueError:
        return _earnings_page(
            request, session, stored, error="日付として読み取れませんでした（例: 2026-09-24）"
        )
    add_earnings_date(session, stored.id, earnings_date)
    return RedirectResponse(url=input_path(stored.ticker, "updated"), status_code=303)
