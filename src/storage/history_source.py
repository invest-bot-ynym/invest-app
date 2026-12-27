"""検証記録の画面の実データ（作り直し③ 設計 8-3）。DB の行を domain の型に直すだけで、判定は `src/ai/` が持つ。"""

from datetime import UTC, date, datetime

from sqlalchemy.orm import Session

from src.ai.answer_check import advice_notice, check_from_json
from src.ai.points import points_from_json
from src.ai.readings import (
    Readings,
    compare_points,
    headline,
    reading_changes,
    readings_from_json,
)
from src.ai.services import AI_SERVICES
from src.domain.clock import JST
from src.domain.history import AnalysisRecord, AnswerDigest, HistorySnapshot
from src.storage.analysis_repo import (
    StoredAnswer,
    StoredPrompt,
    answered_prompts,
    answers_for,
    previous_comparable,
)
from src.storage.instruments_repo import list_instruments

_SERVICE_LABEL = {service.key: service.label for service in AI_SERVICES}

# 前の形の見立ての 1 語（`analysis_answers.evaluation` の値 → 表示）
_OLD_EVALUATION_TEXT = {
    "good": "▲ 良好",
    "steady": "－ 維持",
    "caution": "! 注意",
    "worsened": "▼ 悪化",
    "unknown": "? 不明",
}
_OLD_UNREADABLE = "? 読み取れず"


def readings_by_service(answers: tuple[StoredAnswer, ...]) -> dict[str, Readings]:
    """社の鍵 → 論点ごとの読み。"""
    return {answer.ai_service: readings_from_json(answer.points_json) for answer in answers}


def shown_gist(answer: StoredAnswer) -> str | None:
    """要点。行動の勧めらしい語があった回答では、代わりに知らせの文。"""
    check = check_from_json(answer.check_json)
    advice = None if check is None else advice_notice(check)
    return advice or answer.gist


def _analyzed_on(created_at: datetime) -> date:
    """本文を作った日時（naive は UTC とみなす）を日本の暦日にする。"""
    aware = created_at if created_at.utcoffset() is not None else created_at.replace(tzinfo=UTC)
    return aware.astimezone(JST).date()


def _digest(answer: StoredAnswer, *, is_old_form: bool) -> AnswerDigest:
    label = _SERVICE_LABEL.get(answer.ai_service, answer.ai_service)
    if not is_old_form:
        return AnswerDigest(label, shown_gist(answer), answer.raw_text)
    evaluation = _OLD_EVALUATION_TEXT.get(answer.evaluation or "", _OLD_UNREADABLE)
    return AnswerDigest(label, answer.summary, answer.raw_text, old_evaluation=evaluation)


def _record(session: Session, prompt: StoredPrompt, name: str) -> AnalysisRecord:
    answers = answers_for(session, prompt.id)
    is_old_form = prompt.policy_version is None
    line = None
    changes: tuple[str, ...] = ()
    points = points_from_json(prompt.points_json)
    if points:
        current = readings_by_service(answers)
        line = headline(
            compare_points(points, current), [_SERVICE_LABEL.get(a.ai_service, "") for a in answers]
        )
        previous = previous_comparable(session, prompt)
        before = None if previous is None else readings_by_service(answers_for(session, previous.id))
        _, changes = reading_changes(before, current, points)
    return AnalysisRecord(
        ticker=prompt.symbol,
        name=name,
        analyzed_on=_analyzed_on(prompt.created_at),
        kind=prompt.kind,
        basis_date=prompt.basis_date,
        answers=tuple(_digest(answer, is_old_form=is_old_form) for answer in answers),
        is_old_form=is_old_form,
        headline=line,
        changes=changes,
        counter_symbol=prompt.counter_symbol,
    )


def build_history_snapshot(session: Session, *, now: datetime) -> HistorySnapshot:
    """検証記録の実データ。銘柄が見つからなければ、名前は symbol。"""
    names = {instrument.ticker: instrument.name for instrument in list_instruments(session)}
    records = tuple(
        _record(session, prompt, names.get(prompt.symbol, prompt.symbol))
        for prompt in answered_prompts(session)
    )
    return HistorySnapshot(
        records=records,
        updated_at=now,
        is_sample=False,
        is_loading=False,
        readable=True,
    )
