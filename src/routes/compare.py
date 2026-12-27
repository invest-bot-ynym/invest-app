"""今持っている rotation の銘柄（A）と、持っていない銘柄（B）の比べ（作り直し③ 設計 12-2）。

読む画面（`/holdings/{ticker}/compare/{other}`）は何も書かない。本文の画面（その下の `/prompt`）は、ほかの本文と
同じく GET で本文の行だけを足す。行は A に結び、B は `counter_symbol` に入れる（B を候補として登録しない）。
回答の貼り戻しは `src/routes/prompts.py`。どちらが良いかは、画面にも本文にも書かない。
"""

from datetime import UTC, datetime
from typing import NoReturn

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from src.ai.compare_facts import collect_compare_source
from src.ai.compare_prompt import CompareSource, build_compare_prompt
from src.ai.memos import MemoText
from src.ai.points import POINTS_VERSION, points_to_json
from src.ai.policy import POLICY_VERSION
from src.ai.private_words import PrivateValues
from src.ai.prompt import PromptTooLongError, facts_to_json
from src.market.candidate_list import CandidateDetail
from src.routes.common import _data_id, _instrument_by_ticker, templates
from src.routes.prompts import (
    compare_held,
    compare_pair,
    memo_stop,
    memo_texts,
    prompt_response,
    saved_prompt,
)
from src.storage.ai_readings_source import load_compare_readings
from src.storage.analysis_repo import (
    KIND_COMPARE,
    PromptDraft,
    StoredPrompt,
    ensure_prompt,
)
from src.storage.deps import get_db_session
from src.storage.filing_memos_repo import StoredMemo, private_values, prompt_memos
from src.storage.instruments_repo import StoredInstrument
from src.view.compare_page import build_compare_page
from src.view.prompt_page import PromptStop

router = APIRouter()


def _source(
    session: Session,
    held: StoredInstrument,
    other: CandidateDetail,
    memos: tuple[MemoText, MemoText] | None = None,
) -> CompareSource:
    return collect_compare_source(
        session,
        held,
        other,
        now=datetime.now(UTC).replace(tzinfo=None),
        data_id=_data_id(),
        memos=memos,
    )


def _not_found(session: Session) -> NoReturn:
    """表が無い（マイグレーション未適用）ときも、対象外と同じ 404 にする。"""
    session.rollback()
    raise HTTPException(status_code=404) from None


def _memos(
    session: Session, held: StoredInstrument, other: StoredInstrument | None
) -> tuple[StoredMemo, StoredMemo] | None:
    """両方にあるときだけ、新しい 1 件ずつ（片方だけの説明は比べられない）。"""
    if other is None:
        return None
    a, b = prompt_memos(session, held.id), prompt_memos(session, other.id)
    return (a[0], b[0]) if a and b else None


def _stops(
    session: Session,
    held: StoredInstrument,
    other: StoredInstrument | None,
    memos: tuple[StoredMemo, StoredMemo] | None,
) -> tuple[PromptStop, ...]:
    """本文を作らない理由。どちらのメモも、両方の銘柄の売買の値と照らす（B のメモに A の買値を書くこともある）。"""
    if other is None or memos is None:
        return ()
    a, b = private_values(session, held), private_values(session, other)
    values = PrivateValues(prices=(*a.prices, *b.prices), days=(*a.days, *b.days))
    stops = (
        memo_stop(side.ticker, (memo,), values, f"{side.ticker} の資料メモ")
        for side, memo in zip((held, other), memos, strict=True)
    )
    return tuple(stop for stop in stops if stop is not None)


def _build_prompt(
    session: Session,
    held: StoredInstrument,
    other: CandidateDetail,
    memos: tuple[StoredMemo, StoredMemo] | None,
) -> StoredPrompt | None:
    """今の値で本文を組んで保存する。長すぎれば None。"""
    texts = None
    if memos is not None:
        a_memo, b_memo = memo_texts(memos)
        texts = (a_memo, b_memo)
    source = _source(session, held, other, texts)
    try:
        built = build_compare_prompt(source)
    except PromptTooLongError:
        return None
    return ensure_prompt(
        session,
        PromptDraft(
            instrument_id=held.id,
            symbol=held.ticker,
            kind=KIND_COMPARE,
            basis_date=source.basis_date,
            prompt_text=built.text,
            facts_json=facts_to_json(built.facts),
            policy_version=POLICY_VERSION,
            points_version=POINTS_VERSION,
            points_json=points_to_json(built.points),
            match_code=built.match_code,
            position_no=held.position_no,
            segment=held.segment.value,
            basis_period_end=source.basis_period_end,
            counter_symbol=other.ticker,
        ),
    )


@router.get("/holdings/{ticker}/compare/{other}", response_class=HTMLResponse)
def compare(
    request: Request, ticker: str, other: str, session: Session = Depends(get_db_session)
) -> HTMLResponse:
    """並べた材料と、比べの本文への 3 社の読み。"""
    try:
        held, found = compare_pair(session, ticker.upper(), other.upper())
        view = build_compare_page(
            _source(session, held, found), load_compare_readings(session, held, found.ticker)
        )
    except SQLAlchemyError:
        _not_found(session)
    return templates.TemplateResponse(request=request, name="compare.html", context={"view": view})


@router.get("/holdings/{ticker}/compare/{other}/prompt", response_class=HTMLResponse)
def compare_prompt(
    request: Request,
    ticker: str,
    other: str,
    prompt: int | None = None,
    session: Session = Depends(get_db_session),
) -> HTMLResponse:
    """比べの本文の画面。`?prompt=<id>` の扱いは、1 銘柄の本文と同じ。"""
    try:
        if prompt is not None:
            held = compare_held(session, ticker.upper(), other.upper())
            saved = saved_prompt(session, held, prompt, KIND_COMPARE, other.upper())
            return prompt_response(
                request, session, held, saved, kind=KIND_COMPARE, other=other.upper()
            )
        held, found = compare_pair(session, ticker.upper(), other.upper())
        registered = _instrument_by_ticker(session, found.ticker)
        memos = _memos(session, held, registered)
        stops = _stops(session, held, registered, memos)
        stored = None if stops else _build_prompt(session, held, found, memos)
        return prompt_response(
            request, session, held, stored, kind=KIND_COMPARE, other=found.ticker, stops=stops
        )
    except SQLAlchemyError:
        _not_found(session)
