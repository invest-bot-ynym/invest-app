"""「入力」のタブの 2 つの画面（株 `/settings`・システム `/system`）と、線の値・AI の開き先の編集。"""

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from src.ai.services import project_urls
from src.market.signal_inputs import load_run
from src.market.us_market_calendar import expected_bar_date
from src.routes.common import templates
from src.samples.scenarios import get_holdings_scenario
from src.storage.ai_links_repo import load_ai_links, save_ai_links
from src.storage.deps import get_db_session
from src.storage.input_facts import load_input_facts
from src.storage.instruments_repo import list_instruments
from src.storage.portfolio import build_portfolio_snapshot
from src.storage.price_runs_repo import latest_completed_price_as_of
from src.storage.rule_changes_repo import list_rule_changes
from src.storage.settings_repo import load_settings, save_settings
from src.view.ai_links_form import build_ai_links, parse_ai_links
from src.view.settings import build_settings
from src.view.settings_form import (
    build_rules_edit,
    build_rules_edit_from_raw,
    parse_rules_form,
    reset_rules,
)
from src.view.system import build_system

router = APIRouter()


@router.get("/settings", response_class=HTMLResponse)
def settings(
    request: Request,
    scenario: str | None = None,
    deleted: str | None = None,
    session: Session = Depends(get_db_session),
) -> HTMLResponse:
    """株の入力（下のメニューの「入力」）。既定は DB の実データ。?scenario= 指定時だけダミー表示。

    未知のシナリオは 404（開発用の切替なので黙って既定へ落とさない）。
    """
    if scenario is None:
        snapshot = build_portfolio_snapshot(session)
    else:
        try:
            snapshot = get_holdings_scenario(scenario)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="そのシナリオはありません") from exc

    instruments = list_instruments(session)
    return templates.TemplateResponse(
        request=request,
        name="settings.html",
        context={
            "view": build_settings(
                snapshot,
                instruments,
                facts={stored.id: load_input_facts(session, stored) for stored in instruments},
                is_deleted=deleted == "1",
            )
        },
    )


@router.get("/system", response_class=HTMLResponse)
def system(
    request: Request, saved: str | None = None, session: Session = Depends(get_db_session)
) -> HTMLResponse:
    """システムの入力（線の値・データの状態・変更履歴・保存と端末）。DB のみを見る。"""
    try:
        rule_changes = list_rule_changes(session)
    except SQLAlchemyError:
        # 記録だけが読めない典型は、マイグレーション未適用で
        # テーブルが無いとき。そのために画面全体は隠さない
        rule_changes = None
    # 主役と知らせ（`_data_status.html`）が同じ入口を読む
    data_status = templates.env.globals["current_data_status"]()  # type: ignore[operator]
    # 端末に株価があればその最新の取引日。無ければ PC で取った最後の基準日
    run = load_run(session)
    price_day = (None if run is None else run.latest) or latest_completed_price_as_of(session)
    return templates.TemplateResponse(
        request=request,
        name="system.html",
        context={
            "view": build_system(
                load_settings(session),
                rule_changes=rule_changes,
                price_day=price_day,
                expected_day=expected_bar_date(datetime.now(UTC)),
                data_status=data_status,
                is_saved=saved == "1",
                ai_links=load_ai_links(session),
            )
        },
    )


@router.get("/system/ai-links", response_class=HTMLResponse)
def ai_links(request: Request, session: Session = Depends(get_db_session)) -> HTMLResponse:
    """AI の開き先（Claude・ChatGPT の専用のプロジェクトの URL）。"""
    view = build_ai_links(project_urls(load_ai_links(session)))
    return templates.TemplateResponse(request=request, name="ai_links.html", context={"view": view})


@router.post("/system/ai-links")
async def ai_links_save(
    request: Request, session: Session = Depends(get_db_session)
) -> Response:
    """プロジェクトの URL でなければ保存せず、同じ画面を誤りつきで出す（400）。"""
    raw = {key: str(value) for key, value in (await request.form()).items()}
    links, errors = parse_ai_links(raw)
    if errors:
        return templates.TemplateResponse(
            request=request,
            name="ai_links.html",
            context={"view": build_ai_links(raw, errors)},
            status_code=400,
        )
    save_ai_links(session, links)
    return RedirectResponse(url="/system?saved=1", status_code=303)


@router.get("/settings/rules/edit", response_class=HTMLResponse)
def rules_edit(
    request: Request, session: Session = Depends(get_db_session)
) -> HTMLResponse:
    """運用ルールの編集フォーム。DB のみを見る（シナリオは受け付けない。設定編集仕様 2-2）。"""
    return templates.TemplateResponse(
        request=request,
        name="settings_rules_edit.html",
        context={"view": build_rules_edit(load_settings(session))},
    )


@router.post("/settings/rules/edit")
async def rules_edit_save(
    request: Request, session: Session = Depends(get_db_session)
) -> Response:
    """検証 NG は 400 で再表示（入力保持）。OK は保存して PRG（303 → /system?saved=1）。

    フォームは urlencoded を request.form() で読む。FastAPI の Form() は
    python-multipart が要るため使わない（依存を増やさない）。
    """
    form = await request.form()
    raw = {key: str(value) for key, value in form.items()}
    stored = load_settings(session)
    parsed, errors = parse_rules_form(raw, stored)
    if parsed is None:
        return templates.TemplateResponse(
            request=request,
            name="settings_rules_edit.html",
            context={"view": build_rules_edit_from_raw(raw, errors, stored)},
            status_code=400,
        )
    save_settings(session, parsed)
    return RedirectResponse(url="/system?saved=1", status_code=303)


@router.post("/settings/rules/reset")
def rules_reset(session: Session = Depends(get_db_session)) -> Response:
    """画面に出す項目を既定値に戻す。変わる項目が無ければ何も書かない。"""
    stored = load_settings(session)
    reset = reset_rules(stored)
    if reset == stored:
        return RedirectResponse(url="/system", status_code=303)
    save_settings(session, reset, reason="既定値に戻した")
    return RedirectResponse(url="/system?saved=1", status_code=303)
