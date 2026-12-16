"""dividends テーブルの読み書き。

dedup_key（内容キーの SHA-256）で「新規なら挿入・既存ならスキップ」を行い、
何度取り込んでも増えない冪等な保存にする（配当CSV取り込み仕様 2章・5章）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.domain.types import DividendReceipt
from src.importer.sbi_distribution import ParsedDividend
from src.storage.models import Dividend


@dataclass(frozen=True)
class AddResult:
    new_count: int
    skipped_count: int


def _now_naive_utc(now: datetime | None) -> datetime:
    """naive は UTC とみなす（instruments_repo と同じ規約）。"""
    aware = now or datetime.now(UTC)
    if aware.tzinfo is None:
        return aware
    return aware.astimezone(UTC).replace(tzinfo=None)


def add_dividends(
    session: Session,
    rows: tuple[ParsedDividend, ...],
    *,
    source_file: str,
    now: datetime | None = None,
) -> AddResult:
    """新規行だけ挿入し、既存（同じ dedup_key）はスキップする。

    コミットは1回（＝ファイル単位のトランザクション。仕様 5章）。
    """
    stamp = _now_naive_utc(now)
    keys = [row.dedup_key for row in rows]
    existing = set(
        session.scalars(select(Dividend.dedup_key).where(Dividend.dedup_key.in_(keys)))
    )
    new_count = 0
    for row in rows:
        if row.dedup_key in existing:
            continue
        session.add(
            Dividend(
                received_on=row.received_on,
                account=row.account,
                product=row.product,
                name=row.name,
                ticker=row.ticker,
                quantity=row.quantity,
                amount_jpy=row.amount_jpy,
                dedup_key=row.dedup_key,
                source_file=source_file,
                imported_at=stamp,
            )
        )
        new_count += 1
    session.commit()
    return AddResult(new_count=new_count, skipped_count=len(rows) - new_count)


def count_dividends(session: Session) -> int:
    return session.scalar(select(func.count()).select_from(Dividend)) or 0


def last_imported_at(session: Session) -> datetime | None:
    return session.scalar(select(func.max(Dividend.imported_at)))


def list_receipts(session: Session) -> tuple[DividendReceipt, ...] | None:
    """受取を `received_on` の古い順（同日は id 順）で返す。

    0件は「CSV 未取込」（欠損）を表すため None にする（3d-2 K3）。
    """
    rows = session.scalars(
        select(Dividend).order_by(Dividend.received_on, Dividend.id)
    ).all()
    if not rows:
        return None
    return tuple(
        DividendReceipt(
            received_on=row.received_on,
            ticker=row.ticker,
            amount_jpy=Decimal(row.amount_jpy),
        )
        for row in rows
    )
