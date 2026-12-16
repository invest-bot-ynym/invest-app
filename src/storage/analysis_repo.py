"""AI へ渡すプロンプトと3社の回答の読み書き（4b 設計 B1・B2）。

プロンプトは画面を開いたとき（GET）に組み立てた本文で `ensure_prompt` を呼ぶ。
同じ本文（sha256 一致）の行が既にあればそれを返し、無ければ足す（冪等）。
回答は `(prompt_id, ai_service)` で1行ずつ持ち、貼り直しは上書きする
（`save_answer`）。切り出し・見立ての判定（B3）はこの層より上（`src/ai/answer_parser.py`）
が行い、ここは切り出し済みの列をそのまま保存する。日時は naive UTC。commit はこの層が行う。
"""

import hashlib
from dataclasses import dataclass
from datetime import UTC, date, datetime

from sqlalchemy import exists, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from src.ai.services import AI_SERVICES
from src.storage.models import AnalysisAnswer, AnalysisPrompt


@dataclass(frozen=True)
class StoredPrompt:
    id: int
    instrument_id: int
    symbol: str
    kind: str
    basis_date: date
    prompt_text: str
    prompt_sha256: str
    facts_json: str
    created_at: datetime


@dataclass(frozen=True)
class StoredAnswer:
    prompt_id: int
    ai_service: str
    raw_text: str
    evaluation: str | None
    summary: str | None
    pros: str | None
    cons: str | None
    conditions: str | None
    pasted_at: datetime


def _now_naive_utc(now: datetime | None) -> datetime:
    """naive は UTC とみなす（instruments_repo と同じ規約）。"""
    aware = now or datetime.now(UTC)
    if aware.tzinfo is None:
        return aware
    return aware.astimezone(UTC).replace(tzinfo=None)


def _to_stored_prompt(row: AnalysisPrompt) -> StoredPrompt:
    return StoredPrompt(
        id=row.id,
        instrument_id=row.instrument_id,
        symbol=row.symbol,
        kind=row.kind,
        basis_date=row.basis_date,
        prompt_text=row.prompt_text,
        prompt_sha256=row.prompt_sha256,
        facts_json=row.facts_json,
        created_at=row.created_at,
    )


def _to_stored_answer(row: AnalysisAnswer) -> StoredAnswer:
    return StoredAnswer(
        prompt_id=row.prompt_id,
        ai_service=row.ai_service,
        raw_text=row.raw_text,
        evaluation=row.evaluation,
        summary=row.summary,
        pros=row.pros,
        cons=row.cons,
        conditions=row.conditions,
        pasted_at=row.pasted_at,
    )


def ensure_prompt(
    session: Session,
    *,
    instrument_id: int,
    symbol: str,
    kind: str,
    basis_date: date,
    prompt_text: str,
    facts_json: str,
    now: datetime | None = None,
) -> StoredPrompt:
    """`(instrument_id, kind, sha256(prompt_text))` が在ればそれを返し、無ければ足す（B1）。"""
    sha256 = hashlib.sha256(prompt_text.encode("utf-8")).hexdigest()
    existing = _find_prompt(session, instrument_id=instrument_id, kind=kind, sha256=sha256)
    if existing is not None:
        return existing
    row = AnalysisPrompt(
        instrument_id=instrument_id,
        symbol=symbol,
        kind=kind,
        basis_date=basis_date,
        prompt_text=prompt_text,
        prompt_sha256=sha256,
        facts_json=facts_json,
        created_at=_now_naive_utc(now),
    )
    session.add(row)
    try:
        session.commit()
    except IntegrityError:
        # 同じ画面を同時に開いた別のリクエストが先に足した（一意制約）。取り消して、その行を返す
        session.rollback()
        raced = _find_prompt(session, instrument_id=instrument_id, kind=kind, sha256=sha256)
        if raced is None:
            raise
        return raced
    return _to_stored_prompt(row)


def _find_prompt(
    session: Session, *, instrument_id: int, kind: str, sha256: str
) -> StoredPrompt | None:
    row = session.scalars(
        select(AnalysisPrompt).where(
            AnalysisPrompt.instrument_id == instrument_id,
            AnalysisPrompt.kind == kind,
            AnalysisPrompt.prompt_sha256 == sha256,
        )
    ).first()
    return _to_stored_prompt(row) if row is not None else None


def get_prompt(session: Session, prompt_id: int) -> StoredPrompt | None:
    row = session.get(AnalysisPrompt, prompt_id)
    return _to_stored_prompt(row) if row is not None else None


def save_answer(
    session: Session,
    *,
    prompt_id: int,
    ai_service: str,
    raw_text: str,
    evaluation: str | None,
    summary: str | None,
    pros: str | None,
    cons: str | None,
    conditions: str | None,
    now: datetime | None = None,
) -> None:
    """`(prompt_id, ai_service)` は上書きする（貼り直し）。"""
    row = session.scalars(
        select(AnalysisAnswer).where(
            AnalysisAnswer.prompt_id == prompt_id,
            AnalysisAnswer.ai_service == ai_service,
        )
    ).first()
    if row is None:
        row = AnalysisAnswer(prompt_id=prompt_id, ai_service=ai_service)
        session.add(row)
    row.raw_text = raw_text
    row.evaluation = evaluation
    row.summary = summary
    row.pros = pros
    row.cons = cons
    row.conditions = conditions
    row.pasted_at = _now_naive_utc(now)
    session.commit()


def answers_for(session: Session, prompt_id: int) -> tuple[StoredAnswer, ...]:
    """保存済みの回答を `AI_SERVICES` の順で返す（無い社は含めない）。"""
    rows = session.scalars(
        select(AnalysisAnswer).where(AnalysisAnswer.prompt_id == prompt_id)
    ).all()
    order = {service.key: index for index, service in enumerate(AI_SERVICES)}
    ordered = sorted(rows, key=lambda row: order.get(row.ai_service, len(order)))
    return tuple(_to_stored_answer(row) for row in ordered)


def latest_answered_prompt(
    session: Session,
    *,
    instrument_id: int,
    kind: str,
    before_prompt_id: int | None = None,
) -> StoredPrompt | None:
    """回答が1件以上あるプロンプトのうち最新（`id` の降順）。

    `before_prompt_id` を渡したらそれより前（`id` が小さいもの）だけを対象にする。
    ⚠ 並び順と「前」の判定を同じ `id` に揃える（`created_at` を混ぜると、時刻が同じ・前後したときに
    並びと判定が食い違う）。SQLite の id は既存の最大値より大きく振られるので作成順と一致する。
    """
    query = (
        select(AnalysisPrompt)
        .where(
            AnalysisPrompt.instrument_id == instrument_id,
            AnalysisPrompt.kind == kind,
            exists().where(AnalysisAnswer.prompt_id == AnalysisPrompt.id),
        )
        .order_by(AnalysisPrompt.id.desc())
    )
    if before_prompt_id is not None:
        query = query.where(AnalysisPrompt.id < before_prompt_id)
    row = session.scalars(query.limit(1)).first()
    return _to_stored_prompt(row) if row is not None else None


def answered_prompts(session: Session) -> tuple[StoredPrompt, ...]:
    """回答が1件以上あるプロンプト全部・新しい順（履歴画面）。"""
    rows = session.scalars(
        select(AnalysisPrompt)
        .where(exists().where(AnalysisAnswer.prompt_id == AnalysisPrompt.id))
        .order_by(AnalysisPrompt.id.desc())
    ).all()
    return tuple(_to_stored_prompt(row) for row in rows)
