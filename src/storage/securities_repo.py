"""母集団の読み書き。naive UTC への変換はここだけ。

母集団は「その日の市場の姿」なので、差分を積まず**全置換**する。
上場廃止の追跡を持たないぶん単純で、状態がずれない。
"""

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from src.market.eligibility import Eligibility, JudgedSecurity
from src.storage.models import Security


@dataclass(frozen=True)
class ReplaceResult:
    """置き換えた結果。取り込みバッチが報告に使う。"""

    total: int
    eligible: int
    excluded: int
    pending: int


def _now_naive_utc(now: datetime | None) -> datetime:
    """naive は UTC とみなす（instruments_repo と同じ規約）。"""
    aware = now or datetime.now(UTC)
    if aware.tzinfo is None:
        return aware
    return aware.astimezone(UTC).replace(tzinfo=None)


def replace_securities(
    session: Session,
    rows: tuple[JudgedSecurity, ...],
    *,
    now: datetime | None = None,
) -> ReplaceResult:
    """既存を全部消してから入れ直す。1トランザクションで行う。"""
    stamp = _now_naive_utc(now)
    session.execute(delete(Security))
    session.add_all(
        [
            Security(
                symbol=row.symbol,
                cik=row.cik,
                name=row.name,
                exchange=row.exchange,
                is_etf=row.is_etf,
                is_test_issue=row.is_test_issue,
                financial_status=row.financial_status,
                eligibility=row.eligibility.value,
                reason=row.reason,
                updated_at=stamp,
            )
            for row in rows
        ]
    )
    session.commit()
    return ReplaceResult(
        total=len(rows),
        eligible=sum(r.eligibility is Eligibility.ELIGIBLE for r in rows),
        excluded=sum(r.eligibility is Eligibility.EXCLUDED for r in rows),
        pending=sum(r.eligibility is Eligibility.PENDING for r in rows),
    )


@dataclass(frozen=True)
class EligibleSecurity:
    """スコア計算の対象になる1銘柄。

    ⚠ `security_id` は `securities.id`。並び順の最終キーに使うので、
    画面まで持ち回る。
    """

    security_id: int
    symbol: str
    name: str
    cik: int


def cik_for_symbol(session: Session, symbol: str) -> int | None:
    """`securities.symbol` が一致する行の cik（行が無い・cik が NULL なら None）。

    銘柄詳細画面が symbol から cik を引くための窓口（3d-3 Task 2）。
    """
    return session.scalars(
        select(Security.cik).where(Security.symbol == symbol)
    ).first()


def list_eligible_ciks(session: Session) -> tuple[int, ...]:
    """適格な銘柄の CIK を昇順・重複なしで返す。財務取り込みの対象になる。

    3b（第1段のふるい）で使う想定の関数。3a の時点では呼び出し元が無い。
    """
    query = (
        select(Security.cik)
        .where(Security.eligibility == Eligibility.ELIGIBLE.value)
        .where(Security.cik.is_not(None))
        .distinct()
        .order_by(Security.cik)
    )
    # WHERE で cik IS NOT NULL を掛けているが、型の上では None が残る
    # （SQLAlchemy は WHERE の効果を戻り値の型へ反映しない）。ここで落とす
    return tuple(cik for cik in session.scalars(query).all() if cik is not None)


def list_eligible_securities(session: Session) -> tuple[EligibleSecurity, ...]:
    """適格かつ cik を持つ銘柄を symbol 昇順で返す。

    ⚠ `list_eligible_ciks` は cik だけを返すので画面に使えない。
    こちらは表示に要る項目まで含める（3b-5 で追加）。

    ⚠ ETF は eligibility の判定時点で excluded になる
    （src/market/eligibility.py）ので、is_etf の条件は重ねない。
    """
    rows = session.execute(
        select(Security.id, Security.symbol, Security.name, Security.cik)
        .where(Security.eligibility == Eligibility.ELIGIBLE.value)
        .where(Security.cik.is_not(None))
        .order_by(Security.symbol)
    ).all()
    # WHERE で cik IS NOT NULL を掛けているが、型の上では None が残る
    # （SQLAlchemy は WHERE の効果を戻り値の型へ反映しない）。ここで落とす
    return tuple(
        EligibleSecurity(
            security_id=row.id,
            symbol=row.symbol,
            name=row.name,
            cik=row.cik,
        )
        for row in rows
        if row.cik is not None
    )
