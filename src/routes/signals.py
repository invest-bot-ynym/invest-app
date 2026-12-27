"""合図の説明（`/signals/{kind}`）。"""

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from src.analysis.signals import SignalKind
from src.routes.common import templates
from src.storage.deps import get_db_session
from src.storage.settings_repo import load_settings
from src.view.signal_guide import build_signal_guide

router = APIRouter()


@router.get("/signals/{kind}", response_class=HTMLResponse)
def signal_guide(
    request: Request, kind: str, session: Session = Depends(get_db_session)
) -> HTMLResponse:
    """合図の決まり・理由・外れ・試した結果。知らない種別は 404。"""
    from src.browser import market_entry

    try:
        found = SignalKind(kind)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="その合図はありません") from exc
    return templates.TemplateResponse(
        request=request,
        name="signal_guide.html",
        context={
            "view": build_signal_guide(
                found,
                load_settings(session),
                # ブラウザの外（PC の開発用）では常に None
                market_entry.current_guides(),
                current_path=request.url.path,
            )
        },
    )
