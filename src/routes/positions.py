"""持っている銘柄の操作（合図への判断・全部売った・枠の付け替え・持ち始める・取り消し）。"""

from collections.abc import Mapping
from datetime import UTC, date, datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from src.analysis.segments import Segment
from src.domain.clock import today_jst
from src.domain.types import InstrumentStatus, SecurityKind
from src.routes.common import _instrument_by_ticker, templates
from src.storage import positions_repo, signals_repo, theses_repo
from src.storage.deps import get_db_session
from src.storage.instruments_repo import StoredInstrument, get_instrument
from src.storage.positions_repo import ALLOWED_DIRECTIONS, PositionError
from src.view.inputs import input_path
from src.view.position_forms import (
    USE_CANDIDATE_THESIS_FIELD,
    build_blocked_view,
    build_hold_view,
    build_segment_view,
    build_sold_view,
    parse_hold,
    parse_segment_change,
    parse_sold,
)

router = APIRouter()

_DECISIONS = ("keep", "sell")
_STALE_FORM = "この画面を開いた後に記録が変わりました。開き直して確かめてください"


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _holding_or_404(session: Session, ticker: str) -> StoredInstrument:
    stored = _instrument_by_ticker(session, ticker)
    if stored is None or stored.status is not InstrumentStatus.HOLDING:
        raise HTTPException(status_code=404, detail="保有銘柄にありません")
    return stored


def _by_id_or_404(session: Session, instrument_id: int) -> StoredInstrument:
    stored = get_instrument(session, instrument_id)
    if stored is None:
        raise HTTPException(status_code=404, detail="その銘柄はありません")
    return stored


def _candidate_or_404(session: Session, instrument_id: int) -> StoredInstrument:
    stored = _by_id_or_404(session, instrument_id)
    if stored.status is not InstrumentStatus.CANDIDATE:
        raise HTTPException(status_code=404, detail="候補の銘柄にありません")
    return stored


async def _form(request: Request) -> dict[str, str]:
    form = await request.form()
    return {key: str(value) for key, value in form.items()}


def _see_other(url: str) -> RedirectResponse:
    return RedirectResponse(url=url, status_code=303)


def _page(request: Request, template: str, view: object, status_code: int = 200) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request, name=template, context={"view": view}, status_code=status_code
    )


# ---- 合図への判断 ----


@router.post("/holdings/{ticker}/signals/{event_id}/decision")
async def decision_save(
    request: Request, ticker: str, event_id: int, session: Session = Depends(get_db_session)
) -> Response:
    stored = _holding_or_404(session, ticker)
    if positions_repo.current_event(session, stored, event_id) is None:
        raise HTTPException(status_code=404, detail="その合図はありません")
    decision = (await _form(request)).get("decision", "")
    if decision not in _DECISIONS:
        raise HTTPException(status_code=400, detail="判断を選んでください")
    positions_repo.decide_signal(session, stored, event_id, decision, now=_now())
    return _see_other(f"/holdings/{stored.ticker}")


# ---- 全部売った ----


def _sold_page(
    request: Request,
    session: Session,
    stored: StoredInstrument,
    *,
    raw: Mapping[str, str] | None = None,
    errors: Mapping[str, str] | None = None,
) -> HTMLResponse:
    row = signals_repo.latest_evaluation(session, stored.id, stored.run_no)
    view = build_sold_view(
        stored,
        open_kinds=[e.kind for e in positions_repo.open_events(session, stored)],
        default_date=None if row is None else row.trade_date,
        default_price_micros=None if row is None else row.close_micros,
        today=today_jst(),
        raw=raw,
        errors=errors,
    )
    return _page(request, "position_sold.html", view, 400 if errors else 200)


@router.get("/holdings/{ticker}/sold", response_class=HTMLResponse)
def sold_form(
    request: Request, ticker: str, session: Session = Depends(get_db_session)
) -> HTMLResponse:
    return _sold_page(request, session, _holding_or_404(session, ticker))


@router.post("/holdings/{ticker}/sold")
async def sold_save(
    request: Request, ticker: str, session: Session = Depends(get_db_session)
) -> Response:
    stored = _holding_or_404(session, ticker)
    raw = await _form(request)
    row = signals_repo.latest_evaluation(session, stored.id, stored.run_no)
    parsed, errors = parse_sold(
        raw,
        entry_date=stored.entry_date,
        default_price_micros=None if row is None else row.close_micros,
        open_kinds=[e.kind for e in positions_repo.open_events(session, stored)],
        today=today_jst(),
    )
    if parsed is None:
        return _sold_page(request, session, stored, raw=raw, errors=errors)
    positions_repo.sell_all(
        session,
        stored.id,
        exit_date=parsed.exit_date,
        exit_price_micros=parsed.exit_price_micros,
        exit_price_source=parsed.exit_price_source,
        signal_kind=parsed.signal_kind,
        now=_now(),
    )
    return _see_other("/holdings")


# ---- 枠の付け替え ----


def _segment_page(
    request: Request,
    session: Session,
    stored: StoredInstrument,
    *,
    raw: Mapping[str, str] | None = None,
    errors: Mapping[str, str] | None = None,
    blocked: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    allowed = ALLOWED_DIRECTIONS[stored.segment]
    back: tuple[str, str] | None = None
    if not allowed:
        blocked = blocked or "この枠からは変えられません"
    elif positions_repo.fresh_evaluation(session, stored, _now()) is None:
        blocked = positions_repo.NO_FRESH_ROW
        back = ("/holdings", "保有銘柄へ")
    # ETF には仮説を当てないので、仮説の欄もリンクも出さない
    needs_thesis = (
        Segment.MULTIBAGGER in allowed
        and stored.kind is not SecurityKind.ETF
        and theses_repo.current_thesis(session, stored.id, stored.position_no) is None
    )
    view = build_segment_view(
        stored,
        allowed=allowed,
        other_rotation=positions_repo.rotation_holdings(session, exclude_id=stored.id),
        blocked=blocked,
        back=back,
        raw=raw,
        errors=errors,
        needs_thesis=needs_thesis,
        candidate_thesis=(
            theses_repo.current_thesis(session, stored.id, 0) if needs_thesis else None
        ),
    )
    return _page(request, "position_segment.html", view, status_code)


@router.get("/holdings/{ticker}/segment", response_class=HTMLResponse)
def segment_form(
    request: Request, ticker: str, session: Session = Depends(get_db_session)
) -> HTMLResponse:
    return _segment_page(request, session, _holding_or_404(session, ticker))


@router.post("/holdings/{ticker}/segment")
async def segment_save(
    request: Request, ticker: str, session: Session = Depends(get_db_session)
) -> Response:
    stored = _holding_or_404(session, ticker)
    raw = await _form(request)
    parsed, errors = parse_segment_change(raw, allowed=ALLOWED_DIRECTIONS[stored.segment])
    if parsed is None:
        return _segment_page(
            request, session, stored, raw=raw, errors=errors, status_code=400
        )
    segment, reason = parsed
    try:
        positions_repo.change_segment(
            session,
            stored.id,
            to_segment=segment,
            reason=reason,
            now=_now(),
            use_candidate_thesis=raw.get(USE_CANDIDATE_THESIS_FIELD) == "1",
        )
    except PositionError as error:
        return _segment_page(
            request, session, stored, raw=raw, errors={"segment": str(error)}, status_code=400
        )
    return _see_other(input_path(stored.ticker, "updated"))


@router.post("/holdings/{ticker}/segment/undo")
async def segment_undo(
    request: Request, ticker: str, session: Session = Depends(get_db_session)
) -> Response:
    stored = _instrument_by_ticker(session, ticker)
    if stored is None:
        raise HTTPException(status_code=404, detail="その銘柄はありません")
    raw = await _form(request)
    try:
        try:
            position_no = int(raw.get("position_no", ""))
            changed_on = date.fromisoformat(raw.get("changed_on", ""))
        except ValueError:
            raise PositionError(_STALE_FORM) from None
        positions_repo.undo_segment_change(
            session, stored.id, position_no=position_no, changed_on=changed_on, now=_now()
        )
    except PositionError as error:
        view = build_blocked_view(
            stored, kind="undo_segment", message=str(error), back=input_path(stored.ticker)
        )
        return _page(request, "position_segment.html", view, 400)
    return _see_other(input_path(stored.ticker, "undone"))


# ---- 持ち始める ----


def _hold_page(
    request: Request,
    session: Session,
    stored: StoredInstrument,
    *,
    raw: Mapping[str, str] | None = None,
    errors: Mapping[str, str] | None = None,
) -> HTMLResponse:
    view = build_hold_view(
        stored,
        other_rotation=positions_repo.rotation_holdings(session),
        raw=raw,
        errors=errors,
    )
    return _page(request, "position_hold.html", view, 400 if errors else 200)


@router.get("/settings/instruments/{instrument_id}/hold", response_class=HTMLResponse)
def hold_form(
    request: Request, instrument_id: int, session: Session = Depends(get_db_session)
) -> HTMLResponse:
    return _hold_page(request, session, _candidate_or_404(session, instrument_id))


@router.post("/settings/instruments/{instrument_id}/hold")
async def hold_save(
    request: Request, instrument_id: int, session: Session = Depends(get_db_session)
) -> Response:
    stored = _candidate_or_404(session, instrument_id)
    raw = await _form(request)
    parsed, errors = parse_hold(raw, stored)
    if parsed is None:
        return _hold_page(request, session, stored, raw=raw, errors=errors)
    positions_repo.hold(
        session,
        stored.id,
        segment=parsed.segment,
        entry_date=parsed.entry_date,
        entry_price_micros=parsed.entry_price_micros,
        entry_price_source=parsed.entry_price_source,
        now=_now(),
    )
    return _see_other(input_path(stored.ticker, "held"))


@router.post("/settings/instruments/{instrument_id}/undo-sold")
async def sold_undo(
    request: Request, instrument_id: int, session: Session = Depends(get_db_session)
) -> Response:
    stored = _by_id_or_404(session, instrument_id)
    raw = await _form(request)
    try:
        try:
            position_no = int(raw.get("position_no", ""))
        except ValueError:
            raise PositionError(_STALE_FORM) from None
        positions_repo.undo_sold(session, stored.id, position_no=position_no, now=_now())
    except PositionError as error:
        view = build_blocked_view(
            stored, kind="undo_sold", message=str(error), back=input_path(stored.ticker)
        )
        return _page(request, "position_hold.html", view, 400)
    return _see_other(input_path(stored.ticker, "undone"))
