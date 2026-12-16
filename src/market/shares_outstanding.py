"""発行済株式数の取得と採用規則。

companyfacts から EntityCommonStockSharesOutstanding を解析し、
最新かつ信頼できる値を選ぶ。
"""

import math
from dataclasses import dataclass
from datetime import date
from typing import Sequence, TypeAlias

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.storage.models import Security, SharesOutstandingFact

FRESHNESS_DAYS = 200


@dataclass(frozen=True)
class SharesRow:
    """companyfacts の EntityCommonStockSharesOutstanding の1行。"""

    accn: str
    end: date
    filed: date
    form: str
    val: int


@dataclass(frozen=True)
class SharesAvailable:
    """採用できる発行済株式数。"""

    val: int
    end: date
    filed: date
    accn: str


@dataclass(frozen=True)
class SharesMissing:
    """発行済株式数が利用できない理由。"""

    reason: str  # '値が無い' | '値が古い' | '複数クラス株' | '株数が0以下'
    needs_review: bool  # 株数が0以下のときだけ True


SharesResult: TypeAlias = SharesAvailable | SharesMissing


def parse_companyfacts_shares(body: object) -> tuple[SharesRow, ...]:
    """companyfacts から EntityCommonStockSharesOutstanding を抽出。

    Args:
        body: companyfacts API のレスポンス本体

    Returns:
        SharesRow のタプル。キーが無い・units.shares が並び（list）でない場合は空のタプル。
        val が inf・NaN・整数でない小数（1.9 など。切り捨てない）の行は、その行だけ捨てる

    Raises:
        ValueError: body が dict でない、行のキーが欠けている、日付が ISO 形式でない、値が整数に変換できない場合
    """
    if not isinstance(body, dict):
        raise ValueError(f"body must be dict, got {type(body).__name__}")

    try:
        shares_list = body["facts"]["dei"]["EntityCommonStockSharesOutstanding"]["units"]["shares"]
    except (KeyError, TypeError):
        # 途中のキーが無い場合は空のタプル
        return ()
    if not isinstance(shares_list, list):
        # int・None・dict など。その会社の株式数は無いものとして扱う
        return ()

    result = []
    for row in shares_list:
        if not isinstance(row, dict):
            raise ValueError(f"row must be dict, got {type(row).__name__}")

        # 必須キーの存在確認
        required_keys = {"accn", "end", "filed", "form", "val"}
        if not required_keys.issubset(row.keys()):
            missing = required_keys - set(row.keys())
            raise ValueError(f"row missing keys: {missing}")

        try:
            end_date = date.fromisoformat(row["end"])
            filed_date = date.fromisoformat(row["filed"])
            raw_val = row["val"]
            if isinstance(raw_val, float) and not (math.isfinite(raw_val) and raw_val.is_integer()):
                continue  # inf・NaN は int() が OverflowError・ValueError になり、1.9 は黙って切り捨てられる
            val = int(raw_val)
        except (ValueError, TypeError) as e:
            raise ValueError(f"Failed to parse row: {row}") from e

        result.append(SharesRow(
            accn=row["accn"],
            end=end_date,
            filed=filed_date,
            form=row["form"],
            val=val,
        ))

    return tuple(result)


def select_shares(
    rows: Sequence[SharesRow],
    *,
    price_as_of: date,
    multi_class: bool,
) -> SharesResult:
    """複数の発行済株式数の記録から、採用すべき値を選ぶ。

    判定順序（E3'・E4・E5・E6・E7）:
    1. multi_class なら複数クラス株として却下
    2. price_as_of 以前に filed され、かつ end も price_as_of 以前の行だけを候補にする
       （end が評価時点より後の行は、filed が評価時点以前でもデータの誤りとして除く）。
       候補が無ければ値が無い
    3. その中で (end, filed) が最大の行を採る
    4. 鮮度が 200日以上古ければ値が古い
    5. val が 0 以下なら株数が 0 以下
    6. それ以外は採用可能

    Args:
        rows: 候補となる SharesRow のシーケンス
        price_as_of: 株価の基準日（これ以降に filed された記録は使わない）
        multi_class: 複数クラス株かどうか

    Returns:
        SharesAvailable または SharesMissing
    """
    # E3': 複数クラス株なら却下
    if multi_class:
        return SharesMissing("複数クラス株", False)

    # E4: price_as_of 以前に filed され、かつ end も price_as_of 以前の行を抽出
    # （end が評価時点より後の行は、filed が評価時点以前でもデータの誤りとして除く）
    usable = [row for row in rows if row.filed <= price_as_of and row.end <= price_as_of]
    if not usable:
        return SharesMissing("値が無い", False)

    # E5: (end, filed) が最大の行を採る
    best = max(usable, key=lambda r: (r.end, r.filed))

    # E6: 鮮度判定（差分が FRESHNESS_DAYS を超えたら古い）
    age_days = (price_as_of - best.end).days
    if age_days > FRESHNESS_DAYS:
        return SharesMissing("値が古い", False)

    # E7: 株数が 0 以下
    if best.val <= 0:
        return SharesMissing("株数が0以下", True)

    # 採用可能
    return SharesAvailable(
        val=best.val,
        end=best.end,
        filed=best.filed,
        accn=best.accn,
    )


def is_multi_class(session: Session, cik: int) -> bool:
    """その CIK に eligibility='eligible' の銘柄が2つ以上あれば True（E6）。

    複数クラス企業は Ticker ごとに別の Security 行を持つが、companyfacts の
    EntityCommonStockSharesOutstanding は会社全体に1本しか無いため、
    どの銘柄に対応するか一意に決められない。
    """
    count = session.scalar(
        select(func.count())
        .select_from(Security)
        .where(Security.cik == cik, Security.eligibility == "eligible")
    )
    return (count or 0) >= 2


def shares_outstanding_at(session: Session, cik: int, *, price_as_of: date) -> SharesResult:
    """DB に保存した companyfacts の行から、評価時点で採用すべき株数を選ぶ。

    shares_outstanding_facts のその cik の全行を SharesRow にし、
    is_multi_class の判定とあわせて select_shares を呼ぶ。
    """
    rows = session.scalars(
        select(SharesOutstandingFact).where(SharesOutstandingFact.cik == cik)
    ).all()
    shares_rows = tuple(
        SharesRow(
            accn=row.accn,
            end=row.end,
            filed=row.filed,
            form=row.form,
            val=row.val,
        )
        for row in rows
    )
    multi_class = is_multi_class(session, cik)
    return select_shares(shares_rows, price_as_of=price_as_of, multi_class=multi_class)
