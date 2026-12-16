"""発行済株式数の取り込み（Phase 3c-2 Task 4）。

SEC companyfacts API を1社（CIK）ずつ取得し、`parse_companyfacts_shares`
で解析した行を `shares_outstanding_facts` へ冪等に保存する。採用（どの行を
使うか）はここでは行わない。取り込み対象は「最新の価格 run（3c-1）で
`selected` になった銘柄（benchmark を除く）」に絞る（時価総額が要るのは
価格がある銘柄だけのため）。

**1社ごとに commit する**（`price_fetch.py` の「1系列ごとに commit」と同じ
考え方。1社の失敗が他社の取り込みを止めない）。
"""

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

from sqlalchemy import func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from src.market.http import FetchError
from src.market.shares_outstanding import SharesRow, parse_companyfacts_shares
from src.storage.models import (
    PriceFetchRun,
    PriceSelection,
    Security,
    SharesOutstandingFact,
)

logger = logging.getLogger(__name__)

COMPANYFACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"


@dataclass(frozen=True)
class SharesImportSummary:
    targets: int
    inserted_rows: int
    no_value: int
    not_found: int
    failed: int


def shares_targets(session: Session) -> tuple[int, ...]:
    """最新の価格 run（id 最大）で選抜され、benchmark でない銘柄の CIK。

    重複を除き昇順で返す。CIK が NULL の銘柄は除く。
    price run が1つも無ければ ValueError。
    """
    latest_run_id = session.execute(select(func.max(PriceFetchRun.id))).scalar_one()
    if latest_run_id is None:
        raise ValueError("price_fetch_runs がありません（先に prices を実行してください）")

    ciks = (
        session.execute(
            select(Security.cik)
            .join(PriceSelection, PriceSelection.security_id == Security.id)
            .where(
                PriceSelection.price_run_id == latest_run_id,
                PriceSelection.status == "selected",
                PriceSelection.basis != "benchmark",
            )
        )
        .scalars()
        .all()
    )
    return tuple(sorted({cik for cik in ciks if cik is not None}))


def _insert_rows(
    session: Session, cik: int, rows: tuple[SharesRow, ...], *, fetched_at: datetime
) -> int:
    """rows を1行ずつ挿入し、実際に入った行数を返す（既存の identity は無視）。"""
    inserted = 0
    for row in rows:
        stmt = (
            sqlite_insert(SharesOutstandingFact)
            .values(
                cik=cik,
                accn=row.accn,
                end=row.end,
                filed=row.filed,
                form=row.form,
                val=row.val,
                fetched_at=fetched_at,
            )
            .on_conflict_do_nothing(index_elements=["cik", "accn", "end", "val"])
        )
        result = cast(CursorResult[Any], session.execute(stmt))
        inserted += result.rowcount or 0
    return inserted


def import_shares(
    session: Session, *, fetch: Callable[[str], str], now: Callable[[], datetime]
) -> SharesImportSummary:
    targets = shares_targets(session)
    inserted_rows = 0
    no_value = 0
    not_found = 0
    failed = 0

    for cik in targets:
        try:
            body = fetch(COMPANYFACTS_URL.format(cik=cik))
            rows = parse_companyfacts_shares(json.loads(body))
        except FetchError as exc:
            if exc.status == 404:
                # SEC は companyfacts 自体が無い CIK（新規上場直後など）に 404 を返す。
                # これは取得の失敗ではなく正常な「値なし」なので failed に数えない。
                not_found += 1
            else:
                session.rollback()
                failed += 1
                logger.warning(
                    "発行済株式数の取得に失敗しました（CIK %d）: %s: %s",
                    cik, type(exc).__name__, exc,
                )
            continue
        except ValueError as exc:
            # json.JSONDecodeError は ValueError の子クラスなので、ここで一緒に受かる
            session.rollback()
            failed += 1
            logger.warning(
                "発行済株式数の解析に失敗しました（CIK %d）: %s: %s",
                cik, type(exc).__name__, exc,
            )
            continue

        if not rows:
            # companyfacts はあるが EntityCommonStockSharesOutstanding タグが無い
            no_value += 1
            continue

        inserted_rows += _insert_rows(session, cik, rows, fetched_at=now())
        session.commit()

    return SharesImportSummary(
        targets=len(targets),
        inserted_rows=inserted_rows,
        no_value=no_value,
        not_found=not_found,
        failed=failed,
    )
