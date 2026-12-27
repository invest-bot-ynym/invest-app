"""「仮説を作る」の画面・下書きを頼む本文・下書きの採用。回答の貼り戻しは `src/routes/prompts.py`。"""

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from src.ai.answer_check import check_from_json
from src.ai.points import POINTS_VERSION, points_to_json
from src.ai.policy import POLICY_VERSION
from src.ai.private_words import private_hits
from src.ai.prompt import PromptTooLongError, facts_to_json
from src.ai.thesis_answer import draft_from_json, why_not_adoptable
from src.ai.thesis_facts import collect_thesis_source
from src.ai.thesis_prompt import build_thesis_prompt
from src.analysis.thesis_checks import ThesisType
from src.domain.types import InstrumentStatus
from src.market.holding_materials import load_public_materials
from src.market.thesis_inputs import numbers_of
from src.routes.common import templates
from src.routes.prompts import (
    memo_stop,
    memo_texts,
    prompt_response,
    saved_prompt,
    thesis_instrument,
)
from src.storage.analysis_repo import (
    KIND_THESIS,
    PromptDraft,
    StoredAnswer,
    StoredPrompt,
    answers_for,
    ensure_prompt,
    thesis_drafts,
)
from src.storage.deps import get_db_session
from src.storage.filing_memos_repo import StoredMemo, private_values, prompt_memos
from src.storage.instruments_repo import StoredInstrument
from src.storage.theses_repo import (
    NewThesis,
    adopt,
    closed_theses,
    current_thesis,
    thesis_position,
)
from src.view.thesis_page import NO_DATA_TEXT, CompanyBasis, build_thesis_page

router = APIRouter()


def _basis(session: Session, ticker: str) -> CompanyBasis | None:
    """今の会社の材料。材料の行か決算期末が無ければ None。"""
    row = load_public_materials(session, ticker).row
    if row is None or row.basis_period_end is None:
        return None
    return CompanyBasis(numbers_of(row), row.basis_accn, row.basis_period_end)


def _page(
    request: Request,
    session: Session,
    instrument: StoredInstrument,
    *,
    rejected: tuple[StoredAnswer, str] | None = None,
    registered: bool = False,
    status_code: int = 200,
) -> HTMLResponse:
    """`rejected` は採れなかった回答と理由。画面の一覧に無い回答でも、その社の欄に出す。"""
    position_no = thesis_position(instrument)
    current = current_thesis(session, instrument.id, position_no)
    before = None  # 乗換戦略で持ったので写していない、候補の時の仮説
    if current is None and position_no != 0:
        before = current_thesis(session, instrument.id, 0)
    drafts = thesis_drafts(
        session,
        instrument_id=instrument.id,
        position_no=position_no,
        after=None if current is None else current.adopted_at,
    )
    answers = {answer.ai_service: answer for _, answer in drafts}
    if rejected is not None:
        answers[rejected[0].ai_service] = rejected[0]
    return templates.TemplateResponse(
        request=request,
        name="thesis.html",
        context={
            "view": build_thesis_page(
                ticker=instrument.ticker,
                name=instrument.name,
                is_holding=instrument.status is InstrumentStatus.HOLDING,
                current=current,
                candidate_what_grows=None if before is None else before.what_grows,
                basis=_basis(session, instrument.ticker),
                memo_count=len(prompt_memos(session, instrument.id)),
                answers=tuple(answers.values()),
                closed=closed_theses(session, instrument.id),
                private=private_values(session, instrument),
                rejected=None if rejected is None else (rejected[0].ai_service, rejected[1]),
                registered=registered,
            )
        },
        status_code=status_code,
    )


@router.get("/holdings/{ticker}/thesis", response_class=HTMLResponse)
def thesis(
    request: Request,
    ticker: str,
    registered: str | None = None,
    session: Session = Depends(get_db_session),
) -> HTMLResponse:
    return _page(request, session, thesis_instrument(session, ticker), registered=registered == "1")


def _build_prompt(
    session: Session, instrument: StoredInstrument, memos: tuple[StoredMemo, ...]
) -> StoredPrompt | None:
    """今の値で下書きの本文を組んで保存する。長すぎれば None。"""
    source = collect_thesis_source(
        session,
        instrument,
        now=datetime.now(UTC).replace(tzinfo=None),
        memos=memo_texts(memos),
    )
    try:
        built = build_thesis_prompt(source)
    except PromptTooLongError:
        return None
    position_no = thesis_position(instrument)
    current = current_thesis(session, instrument.id, position_no)
    return ensure_prompt(
        session,
        PromptDraft(
            instrument_id=instrument.id,
            symbol=instrument.ticker,
            kind=KIND_THESIS,
            basis_date=source.basis_date,
            prompt_text=built.text,
            facts_json=facts_to_json(built.facts),
            policy_version=POLICY_VERSION,
            points_version=POINTS_VERSION,
            points_json=points_to_json(built.points),
            match_code=built.match_code,
            position_no=position_no,
            segment=instrument.segment.value,
            thesis_id=None if current is None else current.id,
            basis_period_end=source.basis_period_end,
        ),
    )


@router.get("/holdings/{ticker}/thesis/prompt", response_class=HTMLResponse)
def thesis_prompt(
    request: Request,
    ticker: str,
    prompt: int | None = None,
    session: Session = Depends(get_db_session),
) -> HTMLResponse:
    """下書きを頼む本文の画面。`?prompt=<id>` の扱いは持っている銘柄の本文と同じ。

    本文に入れる資料メモに、自分の買値か買った日と同じ数字・日付があれば、本文を作らない。
    """
    try:
        instrument = thesis_instrument(session, ticker)
        if prompt is not None:
            stored = saved_prompt(session, instrument, prompt, KIND_THESIS)
            return prompt_response(request, session, instrument, stored, kind=KIND_THESIS)
        memos = prompt_memos(session, instrument.id)
        stop = memo_stop(ticker, memos, private_values(session, instrument))
        if stop is not None:
            return prompt_response(
                request, session, instrument, None, kind=KIND_THESIS, stops=(stop,)
            )
        built = _build_prompt(session, instrument, memos)
        return prompt_response(request, session, instrument, built, kind=KIND_THESIS)
    except SQLAlchemyError:
        # 表が無い（マイグレーション未適用）ときも、対象外と同じ 404 にする
        session.rollback()
        raise HTTPException(status_code=404) from None


@router.post("/holdings/{ticker}/thesis/adopt/{prompt_id}/{service}")
def thesis_adopt(
    request: Request,
    ticker: str,
    prompt_id: int,
    service: str,
    session: Session = Depends(get_db_session),
) -> Response:
    """下書きを 1 つ採る。採れないときは 400 で同じ画面を出し、その社の欄に理由を出す。"""
    instrument = thesis_instrument(session, ticker)
    stored = saved_prompt(session, instrument, prompt_id, KIND_THESIS)
    answer = next((a for a in answers_for(session, stored.id) if a.ai_service == service), None)
    if answer is None:
        raise HTTPException(status_code=404)

    draft = draft_from_json(answer.points_json)
    hits = (
        ()
        if draft is None
        else private_hits(draft.what_grows, private_values(session, instrument))
    )
    reason = why_not_adoptable(draft, check_from_json(answer.check_json), hits=hits)
    basis = _basis(session, instrument.ticker)
    if draft is None or basis is None or reason is not None:
        return _page(
            request,
            session,
            instrument,
            rejected=(answer, reason or NO_DATA_TEXT),
            status_code=400,
        )
    adopt(
        session,
        instrument,
        NewThesis(
            what_grows=draft.what_grows,
            source=service,
            source_prompt_id=stored.id,
            draft=draft,
            raw_text=answer.raw_text,
            baseline=basis.numbers,
            basis_accn=basis.accn,
            basis_period_end=basis.period_end,
            values=ThesisType(),
        ),
        now=datetime.now(UTC).replace(tzinfo=None),
    )
    return RedirectResponse(url=f"/holdings/{ticker}/thesis#current", status_code=303)
