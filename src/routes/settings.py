"""データ・設定（`/settings`）と、運用ルール・3社のリンクの編集。"""

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from src.routes.common import templates
from src.samples.scenarios import get_holdings_scenario
from src.storage.ai_links_repo import load_ai_links, save_ai_links
from src.storage.deps import get_db_session
from src.storage.dividends_repo import count_dividends, last_imported_at
from src.storage.instruments_repo import list_instruments
from src.storage.portfolio import build_portfolio_snapshot
from src.storage.price_runs_repo import latest_completed_price_as_of
from src.storage.rule_changes_repo import list_rule_changes
from src.storage.settings_repo import load_settings, save_settings
from src.view.ai_links_form import (
    build_ai_links_edit,
    build_ai_links_edit_from_raw,
    parse_ai_links_form,
)
from src.view.settings import build_settings, parse_import_result_params
from src.view.settings_form import (
    build_rules_edit,
    build_rules_edit_from_raw,
    parse_rules_form,
)

router = APIRouter()


@router.get("/settings", response_class=HTMLResponse)
def settings(
    request: Request,
    scenario: str | None = None,
    saved: str | None = None,
    created: str | None = None,
    updated: str | None = None,
    deleted: str | None = None,
    ai_links_saved: str | None = None,
    session: Session = Depends(get_db_session),
) -> HTMLResponse:
    """データ・設定。既定は DB の実データ。?scenario= 指定時だけダミー表示。

    未知のシナリオは 404（開発用の切替なので黙って既定へ落とさない）。
    """
    if scenario is None:
        snapshot = build_portfolio_snapshot(session)
    else:
        try:
            snapshot = get_holdings_scenario(scenario)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="そのシナリオはありません") from exc

    notice = next(
        (
            key
            for key, flag in (
                ("saved", saved),
                ("created", created),
                ("updated", updated),
                ("deleted", deleted),
                ("ai_links_saved", ai_links_saved),
            )
            if flag == "1"
        ),
        None,
    )
    try:
        rule_changes = list_rule_changes(session)
    except SQLAlchemyError:
        # 記録だけが読めない典型は、マイグレーション未適用で
        # テーブルが無いとき。そのために設定画面全体は隠さない
        rule_changes = None
    try:
        ai_links = load_ai_links(session)
    except SQLAlchemyError:
        # ai_service_links も同じ理由（マイグレーション未適用）で読めないことがある
        ai_links = None
    return templates.TemplateResponse(
        request=request,
        name="settings.html",
        context={
            "view": build_settings(
                snapshot,
                stored=load_settings(session),
                instruments=list_instruments(session),
                current_path="/settings",
                notice=notice,
                dividend_count=count_dividends(session),
                dividend_last_import_at=last_imported_at(session),
                price_as_of=latest_completed_price_as_of(session),
                import_results=parse_import_result_params(
                    ok=request.query_params.getlist("ok"),
                    failed=request.query_params.getlist("failed"),
                    none_found=request.query_params.get("imported") == "none",
                ),
                rule_changes=rule_changes,
                ai_links=ai_links,
            )
        },
    )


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
    """検証 NG は 400 で再表示（入力保持）。OK は保存して PRG（303 → /settings?saved=1）。

    フォームは urlencoded を request.form() で読む。FastAPI の Form() は
    python-multipart が要るため使わない（依存を増やさない）。
    """
    form = await request.form()
    raw = {key: str(value) for key, value in form.items()}
    parsed, errors = parse_rules_form(raw)
    if parsed is None:
        return templates.TemplateResponse(
            request=request,
            name="settings_rules_edit.html",
            context={"view": build_rules_edit_from_raw(raw, errors)},
            status_code=400,
        )
    save_settings(session, parsed)
    return RedirectResponse(url="/settings?saved=1", status_code=303)


@router.get("/settings/ai-links/edit", response_class=HTMLResponse)
def ai_links_edit(
    request: Request, session: Session = Depends(get_db_session)
) -> HTMLResponse:
    """3社を開くリンクの編集フォーム。DB のみを見る（rules/edit と同型。B8）。"""
    return templates.TemplateResponse(
        request=request,
        name="settings_ai_links_edit.html",
        context={"view": build_ai_links_edit(load_ai_links(session))},
    )


@router.post("/settings/ai-links/edit")
async def ai_links_edit_save(
    request: Request, session: Session = Depends(get_db_session)
) -> Response:
    """検証 NG は 400 で再表示（入力保持）。OK は保存して PRG（303 → /settings?ai_links_saved=1）。"""
    form = await request.form()
    raw = {key: str(value) for key, value in form.items()}
    parsed, errors = parse_ai_links_form(raw)
    if parsed is None:
        return templates.TemplateResponse(
            request=request,
            name="settings_ai_links_edit.html",
            context={"view": build_ai_links_edit_from_raw(raw, errors)},
            status_code=400,
        )
    save_ai_links(session, parsed)
    return RedirectResponse(url="/settings?ai_links_saved=1", status_code=303)
