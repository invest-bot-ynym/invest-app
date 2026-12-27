"""見送った候補の記録（`candidate_passes`。作り直し② C 部 Task 9・設計 8 章）。

記録するのは銘柄・枠・日・そのときの条件の状態だけで、株価は持たない（振り返りのときに端末が取る）。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.analysis.segments import Segment
from src.storage.models import CandidatePass


@dataclass(frozen=True)
class StoredPass:
    id: int
    ticker: str
    segment: Segment
    passed_on: date
    conditions: Mapping[str, str]  # 条件の鍵 → met・unmet・unknown
    candidates_as_of: date
    rules_version: str


def _stored(row: CandidatePass) -> StoredPass:
    return StoredPass(
        id=row.id,
        ticker=row.ticker,
        segment=Segment(row.segment),
        passed_on=row.passed_on,
        conditions=json.loads(row.conditions),
        candidates_as_of=row.candidates_as_of,
        rules_version=row.rules_version,
    )


def record_pass(
    session: Session,
    *,
    ticker: str,
    segment: Segment,
    passed_on: date,
    conditions: Mapping[str, str],
    candidates_as_of: date,
    rules_version: str,
    now: datetime,
) -> None:
    """見送りを 1 行残す。同じ銘柄・枠・日の行がもうあれば何もしない（最初の状態を残す）。"""
    exists = session.scalar(
        select(CandidatePass.id).where(
            CandidatePass.ticker == ticker,
            CandidatePass.segment == segment.value,
            CandidatePass.passed_on == passed_on,
        )
    )
    if exists is not None:
        return
    session.add(
        CandidatePass(
            ticker=ticker,
            segment=segment.value,
            passed_on=passed_on,
            conditions=json.dumps(dict(conditions), ensure_ascii=False, sort_keys=True),
            candidates_as_of=candidates_as_of,
            rules_version=rules_version,
            created_at=now if now.tzinfo is None else now.astimezone(UTC).replace(tzinfo=None),
        )
    )
    session.commit()


def recent_passes(session: Session, *, limit: int = 10) -> tuple[StoredPass, ...]:
    """新しい順。"""
    rows = session.scalars(
        select(CandidatePass)
        .order_by(CandidatePass.passed_on.desc(), CandidatePass.id.desc())
        .limit(limit)
    )
    return tuple(_stored(row) for row in rows)


def passes_for(session: Session, ticker: str) -> tuple[StoredPass, ...]:
    """1 銘柄の見送り（新しい順）。"""
    rows = session.scalars(
        select(CandidatePass)
        .where(CandidatePass.ticker == ticker)
        .order_by(CandidatePass.passed_on.desc(), CandidatePass.id.desc())
    )
    return tuple(_stored(row) for row in rows)


def last_passed_on(session: Session, segment: Segment) -> dict[str, date]:
    """銘柄 → その枠でいちばん新しく見送った日（候補の一覧に添える）。"""
    rows = session.execute(
        select(CandidatePass.ticker, func.max(CandidatePass.passed_on))
        .where(CandidatePass.segment == segment.value)
        .group_by(CandidatePass.ticker)
    )
    return {ticker: day for ticker, day in rows}


def delete_pass(session: Session, pass_id: int) -> bool:
    """見送りの取り消し。行が無ければ False。"""
    row = session.get(CandidatePass, pass_id)
    if row is None:
        return False
    session.delete(row)
    session.commit()
    return True
