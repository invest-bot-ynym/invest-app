"""「市場」の画面（`/market`）。GET だけで、DB は読まない（数字は、端末が当てた候補の一式が持つ）。"""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from src.routes.common import templates
from src.view.market_page import build_market_page
from src.view.prompt_page import today_jst

router = APIRouter()


@router.get("/market", response_class=HTMLResponse)
def market(request: Request) -> HTMLResponse:
    from src.browser import market_entry

    # ブラウザの外（PC の開発用）では常に None
    view = build_market_page(
        market_entry.current_market(), today=today_jst(), is_loaded=market_entry.has_overlay()
    )
    return templates.TemplateResponse(request=request, name="market.html", context={"view": view})
