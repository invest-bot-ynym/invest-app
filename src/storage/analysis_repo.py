"""AI へ渡す本文と 3 社の回答の読み書き（作り直し③ 設計 5-1・8・14 章）。

本文は画面を開いたとき（GET）に組み立てて `ensure_prompt` で保存する。同じ鍵の行があればそれを返す（冪等）。
回答は `(prompt_id, ai_service)` で 1 行ずつ持ち、貼り直しは上書きする。切り出しと照合は `src/ai/` が行い、
ここは済んだ値をそのまま保存する。日時は naive UTC。commit はこの層が行う。

前の形（`policy_version` が NULL）の行は、記録の画面で読むだけ。
"""

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, cast

from sqlalchemy import and_, exists, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from src.ai.services import AI_SERVICES
from src.storage.models import AnalysisAnswer, AnalysisPrompt

KIND_HOLDING = "holding"
KIND_THESIS = "thesis"  # 仮説の下書き
KIND_CANDIDATE = "candidate"  # 持っていない候補の材料の読み
KIND_COMPARE = "compare"  # 今の乗換の銘柄と候補の比べ（相手は `counter_symbol`）
KIND_OLD = "regular"


@dataclass(frozen=True)
class PromptDraft:
    """保存する本文 1 つ。`position_no` は持っていない銘柄では 0。"""

    instrument_id: int
    symbol: str
    kind: str
    basis_date: date
    prompt_text: str
    facts_json: str
    policy_version: int
    points_version: int
    points_json: str
    match_code: str
    position_no: int
    segment: str
    thesis_id: int | None = None
    basis_period_end: date | None = None
    counter_symbol: str | None = None


@dataclass(frozen=True)
class StoredPrompt:
    """`policy_version` が None なら前の形（足した列は全部 None）。"""

    id: int
    instrument_id: int
    symbol: str
    kind: str
    basis_date: date
    prompt_text: str
    prompt_sha256: str
    facts_json: str
    created_at: datetime
    policy_version: int | None
    points_version: int | None
    points_json: str | None
    match_code: str | None
    position_no: int | None
    segment: str | None
    thesis_id: int | None
    basis_period_end: date | None
    counter_symbol: str | None


@dataclass(frozen=True)
class AnswerDraft:
    raw_text: str
    format_version: int
    gist: str | None
    points_json: str
    counter_view: str | None
    unknowns: str | None
    next_facts: str | None
    check_json: str


@dataclass(frozen=True)
class StoredAnswer:
    """前の形の行は `format_version` が None で、`evaluation`・`summary` を持つ。"""

    prompt_id: int
    ai_service: str
    raw_text: str
    evaluation: str | None
    summary: str | None
    pasted_at: datetime
    format_version: int | None
    gist: str | None
    points_json: str | None
    counter_view: str | None
    unknowns: str | None
    next_facts: str | None
    check_json: str | None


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
        policy_version=row.policy_version,
        points_version=row.points_version,
        points_json=row.points_json,
        match_code=row.match_code,
        position_no=row.position_no,
        segment=row.segment,
        thesis_id=row.thesis_id,
        basis_period_end=row.basis_period_end,
        counter_symbol=row.counter_symbol,
    )


def _to_stored_answer(row: AnalysisAnswer) -> StoredAnswer:
    return StoredAnswer(
        prompt_id=row.prompt_id,
        ai_service=row.ai_service,
        raw_text=row.raw_text,
        evaluation=row.evaluation,
        summary=row.summary,
        pasted_at=row.pasted_at,
        format_version=row.format_version,
        gist=row.gist,
        points_json=row.points_json,
        counter_view=row.counter_view,
        unknowns=row.unknowns,
        next_facts=row.next_facts,
        check_json=row.check_json,
    )


# ---- 本文 ----


def prompt_key(prompt_text: str, position_no: int, thesis_id: int | None) -> str:
    """同じ本文を 1 行にまとめる鍵。買い直した後・仮説を作り直した後に、前の行を使い回さない。"""
    parts = json.dumps([prompt_text, position_no, thesis_id], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(parts.encode("utf-8")).hexdigest()


def ensure_prompt(
    session: Session, draft: PromptDraft, *, now: datetime | None = None
) -> StoredPrompt:
    """同じ銘柄・種類・鍵の行が在ればそれを返し、無ければ足す。"""
    key = prompt_key(draft.prompt_text, draft.position_no, draft.thesis_id)
    existing = _find_prompt(session, draft.instrument_id, draft.kind, key)
    if existing is not None:
        return existing
    row = AnalysisPrompt(
        instrument_id=draft.instrument_id,
        symbol=draft.symbol,
        kind=draft.kind,
        basis_date=draft.basis_date,
        prompt_text=draft.prompt_text,
        prompt_sha256=key,
        facts_json=draft.facts_json,
        created_at=_now_naive_utc(now),
        policy_version=draft.policy_version,
        points_version=draft.points_version,
        points_json=draft.points_json,
        match_code=draft.match_code,
        position_no=draft.position_no,
        segment=draft.segment,
        thesis_id=draft.thesis_id,
        basis_period_end=draft.basis_period_end,
        counter_symbol=draft.counter_symbol,
    )
    session.add(row)
    try:
        session.commit()
    except IntegrityError:
        # 同じ画面を同時に開いた別のリクエストが先に足した（一意制約）。取り消して、その行を返す
        session.rollback()
        raced = _find_prompt(session, draft.instrument_id, draft.kind, key)
        if raced is None:
            raise
        return raced
    return _to_stored_prompt(row)


_DRAFT_TEXTS = ("symbol", "kind", "prompt_text", "facts_json", "points_json", "match_code", "segment")
_DRAFT_NUMBERS = ("policy_version", "points_version", "position_no")


def draft_values(row: AnalysisPrompt) -> dict[str, Any]:
    """本文の行を、別の端末の DB にもう一度足せる形（JSON にできる値）にする。銘柄の id は入れない。

    `created_at`（作った時刻）は `PromptDraft` に無いので、足す側が `ensure_prompt` の `now` に渡す。
    """
    values = {name: getattr(row, name) for name in (*_DRAFT_TEXTS, *_DRAFT_NUMBERS)}
    period_end = row.basis_period_end
    return {
        **values,
        "basis_date": row.basis_date.isoformat(),
        "basis_period_end": None if period_end is None else period_end.isoformat(),
        "thesis_id": row.thesis_id,
        "counter_symbol": row.counter_symbol,
        "created_at": row.created_at.isoformat(),
    }


def draft_from_values(instrument_id: int, values: Mapping[str, Any]) -> PromptDraft:
    """`draft_values` の逆。欠けた・型の違う値は `ValueError`。"""
    texts = {name: values.get(name) for name in _DRAFT_TEXTS}
    numbers = {name: values.get(name) for name in _DRAFT_NUMBERS}
    thesis_id, counter = values.get("thesis_id"), values.get("counter_symbol")
    period_end = values.get("basis_period_end")
    if (
        not all(isinstance(value, str) for value in texts.values())
        or not all(type(value) is int for value in numbers.values())
        or not (thesis_id is None or type(thesis_id) is int)
        or not (counter is None or isinstance(counter, str))
    ):
        raise ValueError("本文の控えの形が違います")
    return PromptDraft(
        instrument_id=instrument_id,
        basis_date=date.fromisoformat(str(values.get("basis_date"))),
        basis_period_end=None if period_end is None else date.fromisoformat(str(period_end)),
        thesis_id=thesis_id,
        counter_symbol=counter,
        **cast(dict[str, Any], texts),
        **cast(dict[str, Any], numbers),
    )


def _find_prompt(session: Session, instrument_id: int, kind: str, key: str) -> StoredPrompt | None:
    row = session.scalars(
        select(AnalysisPrompt).where(
            AnalysisPrompt.instrument_id == instrument_id,
            AnalysisPrompt.kind == kind,
            AnalysisPrompt.prompt_sha256 == key,
        )
    ).first()
    return _to_stored_prompt(row) if row is not None else None


def get_prompt(session: Session, prompt_id: int) -> StoredPrompt | None:
    row = session.get(AnalysisPrompt, prompt_id)
    return _to_stored_prompt(row) if row is not None else None


def prompt_by_code(
    session: Session, *, instrument_id: int, kind: str, position_no: int, match_code: str
) -> StoredPrompt | None:
    """照合の印が同じ本文（同じ銘柄・種類・保有。いちばん新しいもの）。"""
    row = session.scalars(
        select(AnalysisPrompt)
        .where(
            AnalysisPrompt.instrument_id == instrument_id,
            AnalysisPrompt.kind == kind,
            AnalysisPrompt.position_no == position_no,
            AnalysisPrompt.match_code == match_code,
        )
        .order_by(AnalysisPrompt.id.desc())
    ).first()
    return _to_stored_prompt(row) if row is not None else None


# ---- 回答 ----


def save_answer(
    session: Session,
    *,
    prompt_id: int,
    ai_service: str,
    draft: AnswerDraft,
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
    row.raw_text = draft.raw_text
    row.format_version = draft.format_version
    row.gist = draft.gist
    row.points_json = draft.points_json
    row.counter_view = draft.counter_view
    row.unknowns = draft.unknowns
    row.next_facts = draft.next_facts
    row.check_json = draft.check_json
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


# ---- 回答のある本文 ----
# 新しさは、本文を作った時刻 → `id` の順で決める。`id` だけでは決められない（別の端末で作った古い本文は、
# 当て直しのときに新しい `id` で足される。作った時刻は `draft_values` が引き継ぐ）
_NEWEST_FIRST = (AnalysisPrompt.created_at.desc(), AnalysisPrompt.id.desc())

_ANSWERED = exists().where(AnalysisAnswer.prompt_id == AnalysisPrompt.id)


def latest_answered(
    session: Session,
    *,
    instrument_id: int,
    kind: str,
    position_no: int,
    counter_symbol: str | None = None,
) -> StoredPrompt | None:
    """その種類・保有（持っていない銘柄は 0 番）・比べる相手についての、回答が 1 件以上ある最新の本文。"""
    row = session.scalars(
        select(AnalysisPrompt)
        .where(
            AnalysisPrompt.instrument_id == instrument_id,
            AnalysisPrompt.kind == kind,
            AnalysisPrompt.position_no == position_no,
            AnalysisPrompt.counter_symbol.is_not_distinct_from(counter_symbol),
            _ANSWERED,
        )
        .order_by(*_NEWEST_FIRST)
        .limit(1)
    ).first()
    return _to_stored_prompt(row) if row is not None else None


def answered_holdings(
    session: Session, *, instrument_id: int, position_no: int
) -> tuple[StoredPrompt, ...]:
    """今の保有について聞いた本文のうち、回答が 1 件以上あるもの（新しい順。前の形は除く）。"""
    rows = session.scalars(
        select(AnalysisPrompt)
        .where(
            AnalysisPrompt.instrument_id == instrument_id,
            AnalysisPrompt.kind == KIND_HOLDING,
            AnalysisPrompt.position_no == position_no,
            AnalysisPrompt.policy_version.is_not(None),
            _ANSWERED,
        )
        .order_by(*_NEWEST_FIRST)
    ).all()
    return tuple(_to_stored_prompt(row) for row in rows)


def previous_comparable(session: Session, prompt: StoredPrompt) -> StoredPrompt | None:
    """前回として比べてよい 1 つ前の本文。種類・保有・枠・仮説・比べる相手のどれかが違えば比べない。"""
    if prompt.policy_version is None:
        return None
    row = session.scalars(
        select(AnalysisPrompt)
        .where(
            AnalysisPrompt.instrument_id == prompt.instrument_id,
            AnalysisPrompt.kind == prompt.kind,
            AnalysisPrompt.policy_version.is_not(None),
            AnalysisPrompt.position_no.is_not_distinct_from(prompt.position_no),
            AnalysisPrompt.segment.is_not_distinct_from(prompt.segment),
            AnalysisPrompt.thesis_id.is_not_distinct_from(prompt.thesis_id),
            AnalysisPrompt.counter_symbol.is_not_distinct_from(prompt.counter_symbol),
            or_(
                AnalysisPrompt.created_at < prompt.created_at,
                and_(
                    AnalysisPrompt.created_at == prompt.created_at, AnalysisPrompt.id < prompt.id
                ),
            ),
            _ANSWERED,
        )
        .order_by(*_NEWEST_FIRST)
        .limit(1)
    ).first()
    return _to_stored_prompt(row) if row is not None else None


def has_earlier_answer(
    session: Session, *, instrument_id: int, position_no: int, basis_period_end: date, before: date
) -> bool:
    """その決算期について、`before` より前の基準日の本文に、今の保有での回答があるか。

    同じ基準日の回答は数えない。数えると、1 社目を貼った後に開き直した本文が変わり、残りの社の回答が別の本文に割れる。
    """
    found = session.scalar(
        select(AnalysisPrompt.id)
        .where(
            AnalysisPrompt.instrument_id == instrument_id,
            AnalysisPrompt.kind == KIND_HOLDING,
            AnalysisPrompt.position_no == position_no,
            AnalysisPrompt.basis_period_end == basis_period_end,
            AnalysisPrompt.basis_date < before,
            _ANSWERED,
        )
        .limit(1)
    )
    return found is not None


def has_old_answers(session: Session, instrument_id: int) -> bool:
    """前の形の回答が残っているか（記録の画面への案内に使う）。"""
    found = session.scalar(
        select(AnalysisPrompt.id)
        .where(
            AnalysisPrompt.instrument_id == instrument_id,
            AnalysisPrompt.policy_version.is_(None),
            _ANSWERED,
        )
        .limit(1)
    )
    return found is not None


def answered_prompts(session: Session) -> tuple[StoredPrompt, ...]:
    """回答が 1 件以上ある本文の全部・新しい順（記録の画面）。

    仮説の下書きは論点の見比べではないので出さない（「仮説を作る」の画面で読む）。
    """
    rows = session.scalars(
        select(AnalysisPrompt)
        .where(AnalysisPrompt.kind != KIND_THESIS, _ANSWERED)
        .order_by(*_NEWEST_FIRST)
    ).all()
    return tuple(_to_stored_prompt(row) for row in rows)


# ---- 仮説の下書き ----


def thesis_drafts(
    session: Session, *, instrument_id: int, position_no: int, after: datetime | None
) -> tuple[tuple[StoredPrompt, StoredAnswer], ...]:
    """その保有の仮説の下書きの回答を、社ごとにいちばん新しく貼った 1 つずつ（`AI_SERVICES` の順）。

    `after` があれば、それより後に貼ったものだけ（今の仮説を採る前の下書きは出さない）。
    """
    query = (
        select(AnalysisPrompt, AnalysisAnswer)
        .join(AnalysisAnswer, AnalysisAnswer.prompt_id == AnalysisPrompt.id)
        .where(
            AnalysisPrompt.instrument_id == instrument_id,
            AnalysisPrompt.kind == KIND_THESIS,
            AnalysisPrompt.position_no == position_no,
        )
        .order_by(AnalysisAnswer.pasted_at.desc(), AnalysisAnswer.id.desc())
    )
    if after is not None:
        query = query.where(AnalysisAnswer.pasted_at > _now_naive_utc(after))
    latest: dict[str, tuple[StoredPrompt, StoredAnswer]] = {}
    for prompt, answer in session.execute(query):
        latest.setdefault(answer.ai_service, (_to_stored_prompt(prompt), _to_stored_answer(answer)))
    return tuple(latest[service.key] for service in AI_SERVICES if service.key in latest)
