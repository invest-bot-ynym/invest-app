"""次に買う候補（`/screening`）。"""

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from src.analysis.segments import Segment
from src.domain.screening import Market
from src.domain.types import Settings
from src.market.candidate_list import load_candidates
from src.market.us_market_time import to_new_york
from src.routes.common import _data_id, templates
from src.samples.screening_scenarios import get_screening_scenario
from src.storage.deps import get_db_session
from src.storage.settings_repo import load_settings
from src.view.screening import build_japan, build_screening

router = APIRouter()


@router.get("/screening", response_class=HTMLResponse)
def screening(
    request: Request,
    market: str = Market.US.value,
    segment: str = Segment.ROTATION.value,
    scenario: str | None = None,
    session: Session = Depends(get_db_session),
) -> HTMLResponse:
    """枠ごとの候補。`?scenario=` を付けたときだけダミー表示（DB を読まない）。

    market / segment / scenario の知らない値は 404。日本株は案内だけで、DB を読まない。
    ⚠ DB の読み取りの失敗は握り潰さず、`db_not_ready` へ伝える（架空の銘柄で画面を埋めない）。
    """
    try:
        market_value = Market(market)
        segment_value = Segment(segment)
        sample = None if scenario is None else get_screening_scenario(scenario, segment_value)
    except (ValueError, KeyError) as exc:
        raise HTTPException(status_code=404, detail="その表示はありません") from exc

    if market_value is Market.JP:
        view = build_japan(segment_value)
    elif sample is not None:
        view = build_screening(
            sample, risk_days=Settings().earnings_risk_days, is_sample=True, scenario=scenario
        )
    else:
        settings = load_settings(session)
        found = load_candidates(
            session,
            segment_value,
            limit=settings.candidate_count,
            today=to_new_york(datetime.now(UTC).replace(tzinfo=None)).date(),
            risk_days=settings.earnings_risk_days,
            data_id=_data_id(),
        )
        from src.browser import market_entry

        view = build_screening(
            found, risk_days=settings.earnings_risk_days, followup=market_entry.current_followup()
        )

    return templates.TemplateResponse(request=request, name="screening.html", context={"view": view})
