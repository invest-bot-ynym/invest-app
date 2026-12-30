"""端末が当てた候補の一式の読み書き（作り直し② C 部 Task 6）。

置き場③の一式（`src/market/candidate_overlay.py`）を、市場データの `candidate_sets`・`candidate_rows` に
入れる。持つのは 1 つの一式だけ。

株価の位置は、条件の結果と同じ JSON の列（`checks`）に入れる。この表は端末だけが書くが、列を足すと市場の版が上がり、
公開データを作り直すまでアプリを開けなくなるため。列を分けるのは、次に市場の版を上げるときにする。
"""

import json
from collections.abc import Collection
from dataclasses import asdict, dataclass
from datetime import date, datetime

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from src.analysis.candidates import PricePosition
from src.market.candidate_overlay import Overlay
from src.storage.models import CandidateRow, CandidateSet, Security


@dataclass(frozen=True)
class StoredCandidate:
    """一式の 1 行。`security_id` と `name` は、今の適格な銘柄で symbol と cik の両方が合うときだけ。"""

    symbol: str
    cik: int
    segment: str  # rotation・multibagger
    state: str  # qualified・overextended・unknown
    rank_value: int | None
    checks: dict[str, str]  # 条件の鍵 → met・unmet・unknown
    position: PricePosition
    security_id: int | None
    name: str | None


@dataclass(frozen=True)
class StoredCandidateSet:
    trade_date: date
    fetched_at: datetime  # naive UTC
    rules_version: str
    materials_version: str
    base_data_id: str
    rows: tuple[StoredCandidate, ...]  # 一式に入っていた順


def _delete_all(session: Session) -> None:
    session.execute(delete(CandidateRow))
    session.execute(delete(CandidateSet))


def replace_set(session: Session, overlay: Overlay) -> None:
    """前の一式を消して `overlay` を入れる。1 トランザクションで、失敗したら前の一式を残す。"""
    try:
        _delete_all(session)
        added = CandidateSet(
            trade_date=overlay.trade_date,
            fetched_at=overlay.fetched_at,
            rules_version=overlay.rules_version,
            materials_version=overlay.materials_version,
            base_data_id=overlay.base_data_id,
        )
        session.add(added)
        session.flush()
        session.add_all(
            [
                CandidateRow(
                    set_id=added.id,
                    symbol=row.symbol,
                    cik=row.cik,
                    segment=row.segment,
                    state=row.state,
                    rank_value=row.rank_value,
                    checks=json.dumps(
                        {"checks": dict(row.checks), "position": asdict(row.position)},
                        sort_keys=True,
                        separators=(",", ":"),
                    ),
                )
                for row in overlay.rows
            ]
        )
        session.commit()
    except BaseException:
        session.rollback()
        raise


def clear_set(session: Session) -> None:
    """当てた一式を消す。"""
    try:
        _delete_all(session)
        session.commit()
    except BaseException:
        session.rollback()
        raise


def qualified_counts(session: Session, *, excluding: Collection[str]) -> tuple[date, dict[str, int]] | None:
    """当ててある一式の取引日と、条件がそろった銘柄の枠ごとの数（`excluding` の銘柄は数えない）。無ければ None。"""
    record = session.execute(
        select(CandidateSet.id, CandidateSet.trade_date).order_by(CandidateSet.id.desc())
    ).first()
    if record is None:
        return None
    rows = session.execute(
        select(CandidateRow.segment, func.count())
        .where(
            CandidateRow.set_id == record.id,
            CandidateRow.state == "qualified",
            CandidateRow.symbol.not_in(list(excluding)),
        )
        .group_by(CandidateRow.segment)
    )
    return record.trade_date, {segment: count for segment, count in rows}


def set_trade_date(session: Session) -> date | None:
    """当ててある一式の取引日。無ければ None。"""
    return session.scalars(
        select(CandidateSet.trade_date).order_by(CandidateSet.id.desc()).limit(1)
    ).first()


def current_set(session: Session) -> StoredCandidateSet | None:
    """当ててある一式。無ければ None。"""
    record = session.scalars(select(CandidateSet).order_by(CandidateSet.id.desc())).first()
    if record is None:
        return None
    rows = session.scalars(
        select(CandidateRow).where(CandidateRow.set_id == record.id).order_by(CandidateRow.id)
    ).all()
    # ticker は別の会社に使い回されるので、symbol と cik の両方が合う行だけに結ぶ。
    # 一式を作った後に適格でなくなった銘柄にも結ばない
    found = session.execute(
        select(Security.symbol, Security.cik, Security.id, Security.name).where(
            Security.symbol.in_([row.symbol for row in rows]), Security.eligibility == "eligible"
        )
    ).all()
    stored = [(row, json.loads(row.checks)) for row in rows]
    linked = {(symbol, cik): (security_id, name) for symbol, cik, security_id, name in found}
    return StoredCandidateSet(
        trade_date=record.trade_date,
        fetched_at=record.fetched_at,
        rules_version=record.rules_version,
        materials_version=record.materials_version,
        base_data_id=record.base_data_id,
        rows=tuple(
            StoredCandidate(
                row.symbol,
                row.cik,
                row.segment,
                row.state,
                row.rank_value,
                values["checks"],
                PricePosition(**values["position"]),
                *linked.get((row.symbol, row.cik), (None, None)),
            )
            for row, values in stored
        ),
    )
