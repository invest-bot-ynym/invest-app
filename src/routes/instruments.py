"""銘柄の登録・編集・削除（`/settings/instruments/...`）。"""

from collections.abc import Callable, Mapping
from typing import TypedDict

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from src.analysis.segments import Segment
from src.domain.labels import INSTRUMENT_FORM_TITLE, second_rotation_notice
from src.domain.types import InstrumentStatus
from src.routes.common import templates
from src.storage import positions_repo
from src.storage.deps import get_db_session
from src.storage.instruments_repo import (
    StoredInstrument,
    create_instrument,
    delete_instrument,
    get_instrument,
    ticker_exists,
    ticker_has_other_trades,
    update_instrument,
)
from src.view.instruments_form import (
    NAME_FIELD,
    SEGMENT_FIELD,
    TICKER_FIELD,
    DeleteConfirmView,
    InstrumentInput,
    build_instrument_form,
    parse_candidate_form,
    parse_holding_form,
    values_from_stored,
)
from src.view.nav import build_nav

router = APIRouter()


_HOLDING_FORM: "_FormConfig" = dict(
    title=INSTRUMENT_FORM_TITLE["new_holding"],
    action="/settings/instruments/new/holding",
    show_entry=True,
    segment_legend="枠",
)
_CANDIDATE_FORM: "_FormConfig" = dict(
    title=INSTRUMENT_FORM_TITLE["new_candidate"],
    action="/settings/instruments/new/candidate",
    show_entry=False,
    segment_legend="買うならどの枠か",
)


def _render_instrument_form(
    request: Request,
    config: "_FormConfig",
    values: Mapping[str, str],
    errors: Mapping[str, str] | None = None,
    status_code: int = 200,
    rotation_notice: str | None = None,
) -> HTMLResponse:
    view = build_instrument_form(
        **config, values=values, errors=errors, rotation_notice=rotation_notice
    )
    return templates.TemplateResponse(
        request=request,
        name="instruments_form.html",
        context={"view": view},
        status_code=status_code,
    )


def _prefill(request: Request) -> dict[str, str]:
    """持っていない銘柄の画面から来たときの初期値（検査は送るときにする）。知らない枠は入れない。"""
    query = request.query_params
    values = {key: query[key] for key in (TICKER_FIELD, NAME_FIELD) if key in query}
    segment = query.get(SEGMENT_FIELD)
    if segment in {option.value for option in Segment}:
        values[SEGMENT_FIELD] = segment
    return values


def _rotation_notice(session: Session) -> str | None:
    """乗換戦略の保有が今 1 つ以上あるときの知らせ（拒まない）。"""
    return second_rotation_notice(positions_repo.rotation_holdings(session))


@router.get("/settings/instruments/new/holding", response_class=HTMLResponse)
def new_holding(request: Request, session: Session = Depends(get_db_session)) -> HTMLResponse:
    """保有の登録フォーム（instruments 仕様 3-2）。"""
    return _render_instrument_form(
        request, _HOLDING_FORM, values=_prefill(request), rotation_notice=_rotation_notice(session)
    )


@router.get("/settings/instruments/new/candidate", response_class=HTMLResponse)
def new_candidate(request: Request) -> HTMLResponse:
    """候補の登録フォーム。買った日・買値の欄は無い（instruments 仕様 3-2）。"""
    return _render_instrument_form(request, _CANDIDATE_FORM, values=_prefill(request))


async def _create_from_form(
    request: Request,
    session: Session,
    *,
    config: "_FormConfig",
    parse: Callable[[Mapping[str, str]], tuple[InstrumentInput | None, dict[str, str]]],
    status: InstrumentStatus,
) -> Response:
    """登録 POST の共通処理。検証 NG は 400 再表示、OK は保存して PRG。"""
    form = await request.form()
    raw = {key: str(value) for key, value in form.items()}
    parsed, errors = parse(raw)
    if parsed is not None and ticker_exists(session, parsed.ticker):
        errors = {**errors, TICKER_FIELD: "このティッカーは登録済みです"}
        parsed = None
    if parsed is None:
        return _render_instrument_form(
            request,
            config,
            values=raw,
            errors=errors,
            status_code=400,
            rotation_notice=(
                _rotation_notice(session) if status is InstrumentStatus.HOLDING else None
            ),
        )
    create_instrument(
        session,
        ticker=parsed.ticker,
        name=parsed.name,
        kind=parsed.kind,
        segment=parsed.segment,
        status=status,
        entry_date=parsed.entry_date,
        entry_price=parsed.entry_price,
        entry_price_source=parsed.entry_price_source,
        thesis=parsed.thesis,
        hold_conditions=parsed.hold_conditions,
        review_conditions=parsed.review_conditions,
        exit_reasons=parsed.exit_reasons,
    )
    return RedirectResponse(url="/settings?created=1", status_code=303)


@router.post("/settings/instruments/new/holding")
async def new_holding_save(
    request: Request, session: Session = Depends(get_db_session)
) -> Response:
    return await _create_from_form(
        request,
        session,
        config=_HOLDING_FORM,
        parse=parse_holding_form,
        status=InstrumentStatus.HOLDING,
    )


@router.post("/settings/instruments/new/candidate")
async def new_candidate_save(
    request: Request, session: Session = Depends(get_db_session)
) -> Response:
    return await _create_from_form(
        request,
        session,
        config=_CANDIDATE_FORM,
        parse=parse_candidate_form,
        status=InstrumentStatus.CANDIDATE,
    )


class _FormConfig(TypedDict):
    """`build_instrument_form(**...)` に渡す構成。status で出し分ける4項目。"""

    title: str
    action: str
    show_entry: bool
    segment_legend: str


def _locked_segment(stored: StoredInstrument) -> Segment | None:
    """保有の枠は編集の画面から変えられない。候補は変えられる。"""
    return stored.segment if stored.status is InstrumentStatus.HOLDING else None


def _form_config_for(stored: StoredInstrument) -> _FormConfig:
    """編集フォームの構成。status で保有用/候補用を出し分ける。"""
    if stored.status is InstrumentStatus.HOLDING:
        return _FormConfig(
            title=INSTRUMENT_FORM_TITLE["edit_holding"],
            action=f"/settings/instruments/{stored.id}/edit",
            show_entry=True,
            segment_legend="枠",
        )
    return _FormConfig(
        title=INSTRUMENT_FORM_TITLE["edit_candidate"],
        action=f"/settings/instruments/{stored.id}/edit",
        show_entry=False,
        segment_legend="買うならどの枠か",
    )


class _PositionLinks(TypedDict, total=False):
    sold_path: str
    segment_path: str
    hold_path: str
    undo_sold: tuple[str, int]


def _position_links(session: Session, stored: StoredInstrument) -> _PositionLinks:
    """編集の画面に置く、操作への入口。"""
    if stored.status is InstrumentStatus.HOLDING:
        return _PositionLinks(
            sold_path=f"/holdings/{stored.ticker}/sold",
            segment_path=f"/holdings/{stored.ticker}/segment",
        )
    links = _PositionLinks(hold_path=f"/settings/instruments/{stored.id}/hold")
    trade = positions_repo.undoable_trade(session, stored)
    if trade is not None:
        links["undo_sold"] = (
            f"/settings/instruments/{stored.id}/undo-sold",
            trade.position_no,
        )
    return links


def _stored_or_404(session: Session, instrument_id: int) -> StoredInstrument:
    stored = get_instrument(session, instrument_id)
    if stored is None:
        raise HTTPException(status_code=404, detail="その銘柄はありません")
    return stored


@router.get("/settings/instruments/{instrument_id}/edit", response_class=HTMLResponse)
def edit_instrument(
    request: Request,
    instrument_id: int,
    session: Session = Depends(get_db_session),
) -> HTMLResponse:
    """編集フォーム。未知の id は 404（instruments 仕様 3-3）。"""
    stored = _stored_or_404(session, instrument_id)
    return templates.TemplateResponse(
        request=request,
        name="instruments_form.html",
        context={
            "view": build_instrument_form(
                **_form_config_for(stored),
                values=values_from_stored(stored),
                locked_segment=_locked_segment(stored),
                delete_path=f"/settings/instruments/{stored.id}/delete",
                show_reason=True,
                entry_price_source=stored.entry_price_source,
                **_position_links(session, stored),
            )
        },
    )


@router.post("/settings/instruments/{instrument_id}/edit")
async def edit_instrument_save(
    request: Request,
    instrument_id: int,
    session: Session = Depends(get_db_session),
) -> Response:
    stored = _stored_or_404(session, instrument_id)
    config = _form_config_for(stored)
    form = await request.form()
    raw = {key: str(value) for key, value in form.items()}
    # 保有は今の保存値を渡す（買った日が空の銘柄・買値の出どころで必須の当て方が変わる）
    parsed, errors = (
        parse_holding_form(raw, existing=stored)
        if stored.status is InstrumentStatus.HOLDING
        else parse_candidate_form(raw)
    )
    if parsed is not None and ticker_exists(
        session, parsed.ticker, exclude_id=stored.id
    ):
        errors = {**errors, TICKER_FIELD: "このティッカーは登録済みです"}
        parsed = None
    if (
        parsed is not None
        and parsed.ticker != stored.ticker
        and ticker_has_other_trades(session, stored, parsed.ticker)
    ):
        errors = {**errors, TICKER_FIELD: "このティッカーには売った記録があるので、変えられません"}
        parsed = None
    if parsed is None:
        return templates.TemplateResponse(
            request=request,
            name="instruments_form.html",
            context={
                "view": build_instrument_form(
                    **config,
                    values=raw,
                    errors=errors,
                    locked_segment=_locked_segment(stored),
                    delete_path=f"/settings/instruments/{stored.id}/delete",
                    show_reason=True,
                    entry_price_source=stored.entry_price_source,
                    **_position_links(session, stored),
                )
            },
            status_code=400,
        )
    update_instrument(
        session,
        stored.id,
        ticker=parsed.ticker,
        name=parsed.name,
        kind=parsed.kind,
        segment=parsed.segment,
        entry_date=parsed.entry_date,
        entry_price=parsed.entry_price,
        entry_price_source=parsed.entry_price_source,
        reason=parsed.reason,
        thesis=parsed.thesis,
        hold_conditions=parsed.hold_conditions,
        review_conditions=parsed.review_conditions,
        exit_reasons=parsed.exit_reasons,
    )
    return RedirectResponse(url="/settings?updated=1", status_code=303)


@router.get("/settings/instruments/{instrument_id}/delete", response_class=HTMLResponse)
def delete_instrument_confirm(
    request: Request,
    instrument_id: int,
    session: Session = Depends(get_db_session),
) -> HTMLResponse:
    """削除の確認ページ（instruments 仕様 3-4）。"""
    stored = _stored_or_404(session, instrument_id)
    return templates.TemplateResponse(
        request=request,
        name="instruments_delete.html",
        context={
            "view": DeleteConfirmView(
                nav=build_nav("/settings"),
                ticker=stored.ticker,
                name=stored.name,
                action=f"/settings/instruments/{stored.id}/delete",
                cancel_path=f"/settings/instruments/{stored.id}/edit",
            )
        },
    )


@router.post("/settings/instruments/{instrument_id}/delete")
def delete_instrument_save(
    instrument_id: int,
    session: Session = Depends(get_db_session),
) -> RedirectResponse:
    _stored_or_404(session, instrument_id)
    delete_instrument(session, instrument_id)
    return RedirectResponse(url="/settings?deleted=1", status_code=303)
