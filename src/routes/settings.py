"""データ・設定（`/settings`）と、運用ルールの編集。"""

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from src.routes.common import templates
from src.samples.scenarios import get_holdings_scenario
from src.storage.deps import get_db_session
from src.storage.instruments_repo import list_instruments
from src.storage.portfolio import build_portfolio_snapshot
from src.storage.price_runs_repo import latest_completed_price_as_of
from src.storage.rule_changes_repo import list_rule_changes
from src.storage.settings_repo import load_settings, save_settings
from src.view.settings import build_settings
from src.view.settings_form import (
    build_rules_edit,
    build_rules_edit_from_raw,
    parse_rules_form,
    reset_rules,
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
                price_as_of=latest_completed_price_as_of(session),
                rule_changes=rule_changes,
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
    return RedirectResponse(url="/settings?saved=1", status_code=303)


@router.post("/settings/rules/reset")
def rules_reset(session: Session = Depends(get_db_session)) -> Response:
    """画面に出す項目を既定値に戻す。変わる項目が無ければ何も書かない。"""
    stored = load_settings(session)
    reset = reset_rules(stored)
    if reset == stored:
        return RedirectResponse(url="/settings", status_code=303)
    save_settings(session, reset, reason="既定値に戻した")
    return RedirectResponse(url="/settings?saved=1", status_code=303)
