"""成績の画面（`/performance`。作り直し② C 部 Task 11。DB には書かない）。"""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from src.market.performance_inputs import load_performance
from src.market.signal_review import load_signal_review
from src.routes.common import templates
from src.storage.candidate_passes_repo import recent_passes
from src.storage.deps import get_db_session
from src.storage.settings_repo import load_settings
from src.view.performance import build_performance

router = APIRouter()


@router.get("/performance", response_class=HTMLResponse)
def performance(request: Request, session: Session = Depends(get_db_session)) -> HTMLResponse:
    """売買の成績と、出た合図・見送った候補の振り返り。見送りの値動きは、押して取った分だけがメモリにある。"""
    # 起動を遅くしないよう、株価の入口は使うときに読み込む（10-boot.js の `_shell_price` と同じ）
    from src.browser import market_entry, price_entry

    view = build_performance(
        load_performance(session),
        settings=load_settings(session),
        signals=load_signal_review(session),
        passes=recent_passes(session),
        pass_results=price_entry.pass_review_results(),
        followup=market_entry.current_followup(),
    )
    return templates.TemplateResponse(request=request, name="performance.html", context={"view": view})
