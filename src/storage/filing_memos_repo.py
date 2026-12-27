"""資料メモ（`filing_memos`）の読み書きと、保存の前に照らす相手（作り直し③ B 部）。

メモは銘柄に付き、保有には付かない（売っても残る。銘柄を消すと `instruments_repo` が一緒に消す）。
"""

from dataclasses import dataclass
from datetime import date, datetime
from fractions import Fraction

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.ai.private_words import PrivateValues
from src.storage.instruments_repo import StoredInstrument
from src.storage.models import ClosedTrade, FilingMemo

_MICROS = 1_000_000
# 本文に入れるメモの数（設計 10 章）
_PROMPT_MEMOS = 2


@dataclass(frozen=True)
class StoredMemo:
    id: int
    instrument_id: int
    symbol: str
    form: str
    filed: date
    accn: str | None
    question_key: str
    memo_text: str
    place: str | None
    use_in_prompt: bool
    created_at: datetime  # naive UTC


def private_values(session: Session, instrument: StoredInstrument) -> PrivateValues:
    """今の保有と、同じ ticker の売り終えた売買の、買値・買った日・枠に入った日の値と日。"""
    trades = session.scalars(select(ClosedTrade).where(ClosedTrade.ticker == instrument.ticker)).all()
    held: tuple[StoredInstrument | ClosedTrade, ...] = (instrument, *trades)
    micros = [m for row in held for m in (row.entry_price_micros, row.segment_entry_value_micros)]
    days = [d for row in held for d in (row.entry_date, row.segment_entry_date)]
    return PrivateValues(
        prices=tuple(dict.fromkeys(Fraction(m, _MICROS) for m in micros if m is not None)),
        days=tuple(dict.fromkeys(d for d in days if d is not None)),
    )


def add_memo(
    session: Session,
    instrument: StoredInstrument,
    *,
    form: str,
    filed: date,
    accn: str | None,
    question_key: str,
    memo_text: str,
    place: str | None,
    now: datetime,
) -> None:
    """メモを 1 件足す。本文に入れる印は付けた状態で始める。`now` は naive UTC。"""
    session.add(
        FilingMemo(
            instrument_id=instrument.id,
            symbol=instrument.ticker,
            form=form,
            filed=filed,
            accn=accn,
            question_key=question_key,
            memo_text=memo_text,
            place=place,
            use_in_prompt=True,
            created_at=now,
        )
    )
    session.commit()


def _stored(row: FilingMemo) -> StoredMemo:
    return StoredMemo(
        id=row.id, instrument_id=row.instrument_id, symbol=row.symbol, form=row.form, filed=row.filed,
        accn=row.accn, question_key=row.question_key, memo_text=row.memo_text, place=row.place,
        use_in_prompt=row.use_in_prompt, created_at=row.created_at,
    )  # fmt: skip


def memos_for(session: Session, instrument_id: int) -> tuple[StoredMemo, ...]:
    """その銘柄のメモ（新しい順）。"""
    rows = session.scalars(
        select(FilingMemo)
        .where(FilingMemo.instrument_id == instrument_id)
        .order_by(FilingMemo.created_at.desc(), FilingMemo.id.desc())
    )
    return tuple(_stored(row) for row in rows)


def prompt_memos(session: Session, instrument_id: int) -> tuple[StoredMemo, ...]:
    """本文に入れるメモ（印のあるものの新しい 2 件）。"""
    used = (memo for memo in memos_for(session, instrument_id) if memo.use_in_prompt)
    return tuple(used)[:_PROMPT_MEMOS]


def set_use(session: Session, memo_id: int, use: bool) -> None:
    row = session.get(FilingMemo, memo_id)
    if row is not None:
        row.use_in_prompt = use
        session.commit()


def delete_memo(session: Session, memo_id: int) -> None:
    row = session.get(FilingMemo, memo_id)
    if row is not None:
        session.delete(row)
        session.commit()
