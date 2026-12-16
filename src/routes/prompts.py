"""保有1銘柄のプロンプトと、3社の回答の貼り戻し。"""

import json
from datetime import UTC, date, datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from src.ai.answer_parser import ANSWER_MAX, normalize_answer_text, parse_answer
from src.ai.facts import collect_prompt_facts
from src.ai.prompt import build_regular_prompt, facts_to_json
from src.ai.services import AI_SERVICES, resolve_links
from src.domain.types import InstrumentStatus
from src.routes.common import _instrument_by_ticker, templates
from src.storage.ai_links_repo import load_ai_links
from src.storage.analysis_repo import (
    answers_for,
    ensure_prompt,
    get_prompt,
    save_answer,
)
from src.storage.deps import get_db_session
from src.view import format as fmt
from src.view.prompt_page import (
    build_answer_forms,
    build_prompt_page,
    build_split_text,
    fact_sources_for,
)

router = APIRouter()


@router.get("/holdings/{ticker}/prompt", response_class=HTMLResponse)
def holding_prompt(
    request: Request,
    ticker: str,
    prompt: int | None = None,
    session: Session = Depends(get_db_session),
) -> HTMLResponse:
    """保有1銘柄のプロンプト（4a・4b B1・B4）。候補・未登録は 404（K7。not_ready へは倒さない）。

    `?prompt=<id>` が無ければ本文を組み立てて `ensure_prompt` で保存する（同じ本文なら
    行は増えない）。在れば保存済みの本文をそのまま出す（組み立て直さない）。
    その銘柄のプロンプトでなければ 404。
    """
    try:
        instrument = _instrument_by_ticker(session, ticker)
        if instrument is None or instrument.status is not InstrumentStatus.HOLDING:
            raise HTTPException(status_code=404)
        links = resolve_links(load_ai_links(session))

        if prompt is None:
            facts = collect_prompt_facts(
                session, instrument, now=datetime.now(UTC).replace(tzinfo=None)
            )
            stored = ensure_prompt(
                session,
                instrument_id=instrument.id,
                symbol=instrument.ticker,
                kind="regular",
                basis_date=date.fromisoformat(facts.basis_date),
                prompt_text=build_regular_prompt(facts),
                facts_json=json.dumps(facts_to_json(facts), ensure_ascii=False, default=str),
            )
            basis_date_text = facts.basis_date
            fact_sources = fact_sources_for(facts)
        else:
            saved = get_prompt(session, prompt)
            if saved is None or saved.instrument_id != instrument.id:
                raise HTTPException(status_code=404)
            stored = saved
            basis_date_text = fmt.ymd(stored.basis_date)
            fact_sources = ()

        answers = answers_for(session, stored.id)
    except SQLAlchemyError:
        # 表が無い（マイグレーション未適用）ときも、対象外と同じ 404 にする
        session.rollback()
        raise HTTPException(status_code=404) from None
    return templates.TemplateResponse(
        request=request,
        name="holding_prompt.html",
        context={
            "view": build_prompt_page(
                ticker=instrument.ticker,
                name=instrument.name,
                basis_date_text=basis_date_text,
                prompt_text=stored.prompt_text,
                fact_sources=fact_sources,
                current_path="/holdings",
                prompt_id=stored.id,
                answers=build_answer_forms(instrument.ticker, stored.id, answers),
                split_text=build_split_text(answers),
                links=links,
            )
        },
    )


@router.post("/holdings/{ticker}/prompt/{prompt_id}/answers/{service}")
async def holding_prompt_answer_save(
    request: Request,
    ticker: str,
    prompt_id: int,
    service: str,
    session: Session = Depends(get_db_session),
) -> Response:
    """3社ぶんの回答の貼り戻し（4b 設計 B4）。

    404: 銘柄が保有でない／プロンプトがその銘柄のものでない／`service` が3値以外。
    検証 NG（空・上限超え）は 400 で同じ画面を再表示し、その社の欄の下に理由（入力は保持）。
    OK は切り出して保存し、303 で `#answers` 付きの GET へ戻す（PRG）。
    """
    instrument = _instrument_by_ticker(session, ticker)
    if instrument is None or instrument.status is not InstrumentStatus.HOLDING:
        raise HTTPException(status_code=404)
    stored = get_prompt(session, prompt_id)
    if stored is None or stored.instrument_id != instrument.id:
        raise HTTPException(status_code=404)
    if service not in {s.key for s in AI_SERVICES}:
        raise HTTPException(status_code=404)

    form = await request.form()
    raw_text = normalize_answer_text(str(form.get("raw_text", "")))
    error_text: str | None = None
    if not raw_text:
        error_text = "答えを貼ってください"
    elif len(raw_text) > ANSWER_MAX:
        error_text = f"{ANSWER_MAX} 文字以内で貼ってください"

    if error_text is not None:
        links = resolve_links(load_ai_links(session))
        answers = answers_for(session, stored.id)
        return templates.TemplateResponse(
            request=request,
            name="holding_prompt.html",
            context={
                "view": build_prompt_page(
                    ticker=instrument.ticker,
                    name=instrument.name,
                    basis_date_text=fmt.ymd(stored.basis_date),
                    prompt_text=stored.prompt_text,
                    fact_sources=(),
                    current_path="/holdings",
                    prompt_id=stored.id,
                    answers=build_answer_forms(
                        instrument.ticker,
                        stored.id,
                        answers,
                        override_service=service,
                        override_raw_text=raw_text,
                        error_service=service,
                        error_text=error_text,
                    ),
                    split_text=build_split_text(answers),
                    links=links,
                )
            },
            status_code=400,
        )

    parsed = parse_answer(raw_text)
    save_answer(
        session,
        prompt_id=stored.id,
        ai_service=service,
        raw_text=raw_text,
        evaluation=parsed.evaluation.value if parsed.evaluation is not None else None,
        summary=parsed.summary,
        pros=parsed.pros,
        cons=parsed.cons,
        conditions=parsed.conditions,
    )
    return RedirectResponse(
        url=f"/holdings/{ticker}/prompt?prompt={prompt_id}#answers", status_code=303
    )
