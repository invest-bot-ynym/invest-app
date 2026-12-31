"""持っている銘柄と候補の本文（AI へ渡す文）と、3 社の回答の貼り戻し。

貼り戻しは、仮説の下書きの本文（作る側は `src/routes/thesis.py`）と、比べの本文（`src/routes/compare.py`）も受ける。
本文の種類で、対象の銘柄と戻る先を分ける。対象を決める関数は、その両方が使うのでここに置く。
資料メモを本文へ入れる形にする所と、自分の売買の値があって本文を作らないときの文も、ここに置いて両方で使う。
"""

from collections.abc import Iterable, Sequence
from datetime import UTC, date, datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from src.ai.answer_parser import ANSWER_MAX, normalize_answer_text
from src.ai.facts import collect_candidate_facts, collect_holding_facts, is_etf
from src.ai.filing_questions import question_label
from src.ai.intake import is_prompt_itself, read_answer
from src.ai.memos import MemoText
from src.ai.points import POINTS_VERSION, points_to_json
from src.ai.policy import POLICY_VERSION
from src.ai.private_words import PrivateValues, private_hits
from src.ai.prompt import PromptTooLongError, build_holding_prompt, facts_to_json
from src.ai.services import AI_SERVICES, service_links
from src.analysis.segments import Segment
from src.domain.types import InstrumentStatus
from src.market.candidate_list import CandidateDetail, load_candidate
from src.market.valuation_run import held_valuation
from src.routes.common import _instrument_by_ticker, templates
from src.routes.holdings import today_new_york
from src.storage.ai_links_repo import load_ai_links
from src.storage.analysis_repo import (
    KIND_CANDIDATE,
    KIND_COMPARE,
    KIND_HOLDING,
    KIND_THESIS,
    AnswerDraft,
    PromptDraft,
    StoredAnswer,
    StoredPrompt,
    answers_for,
    ensure_prompt,
    get_prompt,
    prompt_by_code,
    save_answer,
)
from src.storage.deps import get_db_session
from src.storage.filing_memos_repo import StoredMemo, private_values, prompt_memos
from src.storage.instruments_repo import StoredInstrument
from src.storage.securities_repo import cik_for_symbol
from src.storage.settings_repo import load_settings
from src.storage.theses_repo import current_thesis, thesis_position
from src.view.prompt_page import (
    EMPTY_ERROR,
    PROMPT_PASTED_ERROR,
    WRONG_CODE_TEXT,
    ConfirmView,
    PromptStop,
    RejectedAnswer,
    build_prompt_page,
    earlier_prompt_confirm,
    prompt_path,
    same_answer_text,
    too_many_text,
)

router = APIRouter()

_SERVICE_LABEL = {service.key: service.label for service in AI_SERVICES}


def _asked_instrument(session: Session, ticker: str) -> StoredInstrument:
    """聞ける銘柄（登録してある個別株）。ほかは 404。"""
    instrument = _instrument_by_ticker(session, ticker)
    if instrument is None or is_etf(session, instrument):
        raise HTTPException(status_code=404)
    return instrument


def _asked_kind(instrument: StoredInstrument) -> str:
    """その銘柄に今聞く本文の種類。"""
    return KIND_HOLDING if instrument.status is InstrumentStatus.HOLDING else KIND_CANDIDATE


_OTHER_ERROR = "比べる相手は、持っていない個別株です"


def compare_held(session: Session, ticker: str, other: str) -> StoredInstrument:
    """比べの A（持っている rotation の個別株）。違うとき・相手の B も持っているときは 404。

    保存した本文を開く・回答を貼るときは、これだけを確かめる（公開データが無い日や、B が一覧から
    外れた後でも貼れるようにする）。
    """
    held = _instrument_by_ticker(session, ticker)
    if (
        held is None
        or held.status is not InstrumentStatus.HOLDING
        or held.segment is not Segment.ROTATION
        or is_etf(session, held)
    ):
        raise HTTPException(status_code=404, detail="比べられるのは、持っている rotation の銘柄です")
    registered = _instrument_by_ticker(session, other)
    if registered is not None and registered.status is InstrumentStatus.HOLDING:
        raise HTTPException(status_code=404, detail=_OTHER_ERROR)
    return held


def compare_pair(
    session: Session, ticker: str, other: str
) -> tuple[StoredInstrument, CandidateDetail]:
    """今の値で比べる 2 銘柄（A＝持っている rotation の個別株, B＝持っていない個別株）。どちらかが違えば 404。"""
    held = compare_held(session, ticker, other)
    found = load_candidate(
        session, other, today=today_new_york(), risk_days=load_settings(session).earnings_risk_days
    )
    if found is None or found.is_etf:
        raise HTTPException(status_code=404, detail=_OTHER_ERROR)
    return held, found


def thesis_instrument(session: Session, ticker: str) -> StoredInstrument:
    """仮説を作れる銘柄（multibagger の保有と候補・rotation の保有。個別株だけ）。ほかは理由を添えて 404。"""
    instrument = _instrument_by_ticker(session, ticker)
    if instrument is None:
        raise HTTPException(status_code=404, detail="登録していない銘柄には仮説を作れません")
    if is_etf(session, instrument):
        raise HTTPException(status_code=404, detail="ETF には仮説を作れません")
    rotation_holding = (
        instrument.segment is Segment.ROTATION and instrument.status is InstrumentStatus.HOLDING
    )
    if instrument.segment is not Segment.MULTIBAGGER and not rotation_holding:
        raise HTTPException(
            status_code=404,
            detail="仮説を作れるのは、multibagger の銘柄と、持っている rotation の銘柄です",
        )
    return instrument


def saved_prompt(
    session: Session,
    instrument: StoredInstrument,
    prompt_id: int,
    kind: str,
    counter_symbol: str | None = None,
) -> StoredPrompt:
    """今の保有（持っていなければ 0 番）の本文。別の銘柄や相手・前の保有・前の形・ほかの種類は 404。"""
    stored = get_prompt(session, prompt_id)
    if (
        stored is None
        or stored.instrument_id != instrument.id
        or stored.kind != kind
        or stored.counter_symbol != counter_symbol
        or stored.policy_version is None
        or stored.position_no != thesis_position(instrument)
    ):
        raise HTTPException(status_code=404)
    return stored


def memo_texts(memos: Sequence[StoredMemo]) -> tuple[MemoText, ...]:
    """保存した資料メモを、本文に入れる形にする。"""
    return tuple(
        MemoText(
            memo.form,
            memo.filed,
            question_label(memo.question_key) or memo.question_key,
            memo.memo_text,
        )
        for memo in memos
    )


def _private_stop(
    where: str,
    texts: Iterable[str],
    values: PrivateValues,
    href: str,
    link_text: str,
    link_line: str,
    icon: str,
) -> PromptStop | None:
    """`texts` に自分の売買の値と同じ数字・日付があれば、本文を作らない理由。無ければ None。"""
    hits = [hit for text in texts for hit in private_hits(text, values)]
    if not hits:
        return None
    found = "".join(f"「{hit}」" for hit in hits)
    return PromptStop(
        f"{where}に、自分の買値か買った日と同じ数字・日付があります",
        href,
        link_text,
        remedy=f"同じ数字・日付：{found}",
        link_line=link_line,
        icon=icon,
    )


def memo_stop(
    ticker: str,
    memos: Sequence[StoredMemo],
    values: PrivateValues,
    where: str = "資料メモ",
) -> PromptStop | None:
    """本文に入れる資料メモを調べる。`where` は、比べのように 2 銘柄のメモを使うときの呼び分け。"""
    return _private_stop(
        where,
        (memo.memo_text for memo in memos),
        values,
        f"/holdings/{ticker}/filings",
        "決算の資料を開く",
        "メモを消すか、AI に渡す文から外します",
        "file",
    )


def _stops(
    session: Session, instrument: StoredInstrument, ticker: str, memos: Sequence[StoredMemo]
) -> tuple[PromptStop, ...]:
    """本文を作らない理由。資料メモと、持っている multibagger なら今の仮説の文（候補の本文には入らない）を調べる。"""
    values = private_values(session, instrument)
    thesis = None
    if (
        instrument.segment is Segment.MULTIBAGGER
        and instrument.status is InstrumentStatus.HOLDING
    ):
        thesis = current_thesis(session, instrument.id, thesis_position(instrument))
    thesis_stop = None
    if thesis is not None:
        thesis_stop = _private_stop(
            "仮説の文",
            (thesis.what_grows,),
            values,
            f"/holdings/{ticker}/thesis",
            "仮説を作り直す",
            "作り直すと、AI に渡す文を作れます",
            "edit",
        )
    stops = (memo_stop(ticker, memos, values), thesis_stop)
    return tuple(stop for stop in stops if stop is not None)


def _valuation(
    session: Session, instrument: StoredInstrument, *, is_held: bool, now: datetime
) -> tuple[date, int | None] | None:
    """値段の高さ（core だけ）。持っている銘柄は端末の株価で計算し、候補は一式の値を使う（銘柄の画面と同じ）。"""
    from src.browser import market_entry

    if instrument.segment is not Segment.CORE:
        return None
    cik = cik_for_symbol(session, instrument.ticker)
    if is_held:
        return held_valuation(session, instrument.ticker, cik=cik, as_of=now)
    return market_entry.current_valuation(instrument.ticker, cik)  # ブラウザの外では常に None


def _build_prompt(
    session: Session, instrument: StoredInstrument, memos: Sequence[StoredMemo]
) -> StoredPrompt | None:
    """今の値で本文を組んで保存する。長すぎれば None。"""
    kind = _asked_kind(instrument)
    collect = collect_holding_facts if kind == KIND_HOLDING else collect_candidate_facts
    now = datetime.now(UTC).replace(tzinfo=None)
    source = collect(
        session,
        instrument,
        now=now,
        memos=memo_texts(memos),
        valuation=_valuation(session, instrument, is_held=kind == KIND_HOLDING, now=now),
    )
    try:
        built = build_holding_prompt(source)
    except PromptTooLongError:
        return None
    return ensure_prompt(
        session,
        PromptDraft(
            instrument_id=instrument.id,
            symbol=instrument.ticker,
            kind=kind,
            basis_date=source.basis_date,
            prompt_text=built.text,
            facts_json=facts_to_json(built.facts),
            policy_version=POLICY_VERSION,
            points_version=POINTS_VERSION,
            points_json=points_to_json(built.points),
            match_code=built.match_code,
            position_no=thesis_position(instrument),
            segment=instrument.segment.value,
            thesis_id=source.thesis_id,
            basis_period_end=source.basis_period_end,
        ),
    )


def prompt_response(
    request: Request,
    session: Session,
    instrument: StoredInstrument,
    prompt: StoredPrompt | None,
    *,
    kind: str,
    other: str | None = None,
    rejected: RejectedAnswer | None = None,
    status_code: int = 200,
    stops: tuple[PromptStop, ...] = (),
    registered: bool = False,
) -> HTMLResponse:
    """`other` は比べる相手（比べの本文だけ）。`registered` は、候補に登録して移ってきたとき。"""
    return templates.TemplateResponse(
        request=request,
        name="holding_prompt.html",
        context={
            "view": build_prompt_page(
                ticker=instrument.ticker,
                links=service_links(load_ai_links(session)),
                prompt=prompt,
                answers=() if prompt is None else answers_for(session, prompt.id),
                rejected=rejected,
                kind=kind,
                other=other,
                stops=stops,
                registered=registered,
            )
        },
        status_code=status_code,
    )


@router.get("/holdings/{ticker}/prompt", response_class=HTMLResponse)
def holding_prompt(
    request: Request,
    ticker: str,
    prompt: int | None = None,
    registered: str | None = None,
    session: Session = Depends(get_db_session),
) -> HTMLResponse:
    """本文の画面（持っている銘柄と、登録してある候補）。

    `?prompt=<id>` が無ければ今の値で組んで保存する（同じ本文なら行は増えない）。在れば保存済みの本文を
    そのまま出す（組み立て直さない）。組むときに、本文に入る資料メモか仮説の文に、自分の買値か買った日と
    同じ数字・日付があれば、本文を作らない。
    """
    try:
        instrument = _asked_instrument(session, ticker)
        kind = _asked_kind(instrument)
        if prompt is not None:
            stored = saved_prompt(session, instrument, prompt, kind)
            return prompt_response(request, session, instrument, stored, kind=kind)
        memos = prompt_memos(session, instrument.id)
        stops = _stops(session, instrument, ticker, memos)
        built = None if stops else _build_prompt(session, instrument, memos)
        return prompt_response(
            request,
            session,
            instrument,
            built,
            kind=kind,
            stops=stops,
            registered=registered == "1",
        )
    except SQLAlchemyError:
        # 表が無い（マイグレーション未適用）ときも、対象外と同じ 404 にする
        session.rollback()
        raise HTTPException(status_code=404) from None


def _question(
    session: Session,
    ticker: str,
    prompt: StoredPrompt,
    service: str,
    raw_text: str,
    code: str | None,
    answers: tuple[StoredAnswer, ...],
) -> ConfirmView | None:
    """保存の前に聞くこと。`code` は、本文と違う照合の印（合っている・書かれていないときは None）。"""
    if code is not None:
        earlier = prompt_by_code(
            session,
            instrument_id=prompt.instrument_id,
            kind=prompt.kind,
            position_no=prompt.position_no or 0,
            match_code=code,
        )
        if earlier is not None:
            return earlier_prompt_confirm(ticker, earlier, service)
        return ConfirmView(WRONG_CODE_TEXT)
    for answer in answers:
        if answer.ai_service != service and answer.raw_text == raw_text:
            other = _SERVICE_LABEL.get(answer.ai_service, answer.ai_service)
            return ConfirmView(same_answer_text(other, _SERVICE_LABEL[service]))
    return None


def _judge(
    session: Session,
    ticker: str,
    prompt: StoredPrompt,
    service: str,
    raw_text: str,
    *,
    confirmed: bool,
) -> AnswerDraft | RejectedAnswer:
    """保存する形にするか、保存しない理由を返す。"""
    if not raw_text:
        return RejectedAnswer(service, raw_text, error_text=EMPTY_ERROR)
    if len(raw_text) > ANSWER_MAX:
        return RejectedAnswer(service, raw_text, error_text=too_many_text(ANSWER_MAX))
    if is_prompt_itself(raw_text, prompt):
        return RejectedAnswer(service, raw_text, error_text=PROMPT_PASTED_ERROR)
    draft, check, code = read_answer(raw_text, prompt)
    if not confirmed:
        wrong_code = code if check.code == "mismatch" else None
        answers = answers_for(session, prompt.id)
        question = _question(session, ticker, prompt, service, raw_text, wrong_code, answers)
        if question is not None:
            return RejectedAnswer(service, raw_text, confirm=question)
    return draft


def _answered_instrument(session: Session, ticker: str, asked: StoredPrompt) -> StoredInstrument:
    """`asked` への回答を貼れる銘柄。本文を作った後に、持ち始めた・売った・枠が変わったなら 404。"""
    if asked.kind == KIND_THESIS:
        return thesis_instrument(session, ticker)
    if asked.kind == KIND_COMPARE:
        return compare_held(session, ticker, asked.counter_symbol or "")
    instrument = _asked_instrument(session, ticker)
    if asked.kind != _asked_kind(instrument):
        raise HTTPException(status_code=404)
    return instrument


@router.post("/holdings/{ticker}/prompt/{prompt_id}/answers/{service}")
async def holding_prompt_answer_save(
    request: Request,
    ticker: str,
    prompt_id: int,
    service: str,
    session: Session = Depends(get_db_session),
) -> Response:
    """回答の貼り戻し（どの種類の本文も、銘柄と本文の番号で受ける）。

    保存しないとき（空・上限超え・本文そのもの・確かめが要る）は 400 で同じ画面を出し、入力を残す。
    `confirm=1` は「このまま保存する」を押したとき。保存したら 303 でその社の欄（`#answer-<社>`）へ戻す。
    """
    asked = get_prompt(session, prompt_id)
    if asked is None:
        raise HTTPException(status_code=404)
    instrument = _answered_instrument(session, ticker, asked)
    kind, other = asked.kind, asked.counter_symbol
    stored = saved_prompt(session, instrument, prompt_id, kind, other)
    if service not in _SERVICE_LABEL:
        raise HTTPException(status_code=404)

    form = await request.form()
    raw_text = normalize_answer_text(str(form.get("raw_text", "")))
    confirmed = form.get("confirm") == "1"
    judged = _judge(session, instrument.ticker, stored, service, raw_text, confirmed=confirmed)
    if isinstance(judged, RejectedAnswer):
        return prompt_response(
            request,
            session,
            instrument,
            stored,
            kind=kind,
            other=other,
            rejected=judged,
            status_code=400,
        )
    save_answer(session, prompt_id=stored.id, ai_service=service, draft=judged)
    return RedirectResponse(
        url=f"{prompt_path(ticker, kind, other)}?prompt={prompt_id}#answer-{service}",
        status_code=303,
    )
