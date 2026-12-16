"""検証記録画面の実データ組み立て。仕様 `docs/specs/2026-09-25-4b-answers-design.md` B6。

回答が1件以上あるプロンプト1件につき `AnalysisRecord` を1件組み立てる。
前回との比較は `analysis_repo.latest_answered_prompt` で1つ前のプロンプト（同じ銘柄・
同じ種類・このプロンプトより前）を探し、`compare.change_between` に渡すだけ
（判定ロジックはここに持たない）。DB→domain 型への変換に徹する。
"""

from datetime import UTC, date, datetime

from sqlalchemy.orm import Session

from src.ai.compare import change_between
from src.ai.services import AI_SERVICES
from src.domain.clock import JST
from src.domain.history import (
    AnalysisEvaluation,
    AnalysisKind,
    AnalysisRecord,
    AnswerDigest,
    HistorySnapshot,
)
from src.storage.analysis_repo import (
    StoredAnswer,
    StoredPrompt,
    answered_prompts,
    answers_for,
    latest_answered_prompt,
)
from src.storage.instruments_repo import list_instruments


def _analyzed_on(created_at: datetime) -> date:
    """プロンプトの作成日時（naive は UTC とみなす）を JST の暦日へ直す。

    `src/view/format.py` の `ymd_from_utc` と同じ規約（naive 判定は utcoffset() で行う）。
    """
    aware = created_at if created_at.utcoffset() is not None else created_at.replace(tzinfo=UTC)
    return aware.astimezone(JST).date()


def _evaluation_map(
    answers: tuple[StoredAnswer, ...],
) -> dict[str, AnalysisEvaluation | None]:
    """社の key → 評価（`change_between` に渡す形。設計 B6）。"""
    return {
        answer.ai_service: (
            AnalysisEvaluation(answer.evaluation) if answer.evaluation is not None else None
        )
        for answer in answers
    }


def _digests(answers: tuple[StoredAnswer, ...]) -> tuple[AnswerDigest, ...]:
    """貼られた社だけ、AI_SERVICES の順で `AnswerDigest` に直す（設計 B6）。"""
    by_service = {answer.ai_service: answer for answer in answers}
    digests: list[AnswerDigest] = []
    for service in AI_SERVICES:
        answer = by_service.get(service.key)
        if answer is None:
            continue
        evaluation = (
            AnalysisEvaluation(answer.evaluation) if answer.evaluation is not None else None
        )
        digests.append(
            AnswerDigest(ai_label=service.label, evaluation=evaluation, summary=answer.summary)
        )
    return tuple(digests)


def _record(session: Session, prompt: StoredPrompt, name: str) -> AnalysisRecord:
    answers = answers_for(session, prompt.id)

    previous_prompt = latest_answered_prompt(
        session,
        instrument_id=prompt.instrument_id,
        kind=prompt.kind,
        before_prompt_id=prompt.id,
    )
    previous_map = (
        _evaluation_map(answers_for(session, previous_prompt.id))
        if previous_prompt is not None
        else None
    )
    change_kind, change_text = change_between(previous_map, _evaluation_map(answers))

    return AnalysisRecord(
        ticker=prompt.symbol,
        name=name,
        analyzed_on=_analyzed_on(prompt.created_at),
        kind=AnalysisKind(prompt.kind),
        basis_date=prompt.basis_date,
        answers=_digests(answers),
        change_kind=change_kind,
        change_text=change_text,
    )


def build_history_snapshot(session: Session, *, now: datetime) -> HistorySnapshot:
    """検証記録画面の実データ（設計 B6。銘柄が見つからなければ `name` は symbol）。"""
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
