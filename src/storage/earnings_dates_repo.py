"""次回決算日の手入力の読み書き（rotation 設計 9-6）。

追記のみ。銘柄ごとに `entered_at` が最も新しい行を使う（更新・削除はしない）。
日時は naive UTC（instruments_repo と同じ規約）。commit はこの層が行う。
"""

from datetime import UTC, date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.storage.models import EarningsDate


def _now_naive_utc(now: datetime | None) -> datetime:
    """naive は UTC とみなす（instruments_repo と同じ規約）。"""
    aware = now or datetime.now(UTC)
    if aware.tzinfo is None:
        return aware
    return aware.astimezone(UTC).replace(tzinfo=None)


def add_earnings_date(
    session: Session,
    instrument_id: int,
    earnings_date: date,
    *,
    now: datetime | None = None,
) -> None:
    """決算日を1行追記する（更新・削除はしない。9-6章）。"""
    session.add(
        EarningsDate(
            instrument_id=instrument_id,
            earnings_date=earnings_date,
            entered_at=_now_naive_utc(now),
        )
    )
    session.commit()


def latest_earnings_date(session: Session, instrument_id: int) -> date | None:
    """`entered_at` が最新の行の決算日。同時刻なら `id` が大きいほう（9-6章）。

    1件も無ければ `None`。
    """
    row = session.scalars(
        select(EarningsDate)
        .where(EarningsDate.instrument_id == instrument_id)
        .order_by(EarningsDate.entered_at.desc(), EarningsDate.id.desc())
        .limit(1)
    ).first()
    return row.earnings_date if row is not None else None
