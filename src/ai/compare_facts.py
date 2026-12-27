"""今の乗換の銘柄（A）と候補（B）の比べに使う事実を集める（DB → `CompareSource`。作り直し③ 設計 12-2・15 章）。

⚠ 3 社へ渡る文になる。読むのは公開の値だけで、買値・買った日・判定の記録・4 欄は読まない。

株価の値は、A も B も候補の一式の行から取る（日の違う上昇率を並べない）。A は条件を外れると一式から消えるので、
そのときだけ端末の株価から出す。株価の日・決まりの版・公開データの版が一式とそろわなければ、出さずに理由を書く。
"""

from datetime import date, datetime

from sqlalchemy.orm import Session

from src.ai.compare_prompt import CompareSide, CompareSource
from src.ai.facts import (
    CONDITIONS_NOTE,
    company_facts,
    condition_facts,
    excess_return_fact,
    financial_facts,
    period_notes,
    price_verdicts,
    public_name,
    segment_item,
)
from src.ai.memos import MemoText
from src.ai.prompt import DATA_MISSING, Fact
from src.analysis.segments import Segment
from src.market.candidate_list import (
    CandidateDetail,
    held_rotation_value,
    load_candidate,
)
from src.market.holding_materials import PublicMaterials, load_public_materials
from src.market.us_market_time import to_new_york
from src.storage.candidates_repo import set_trade_date
from src.storage.instruments_repo import StoredInstrument
from src.storage.settings_repo import load_settings

_NOT_IN_SET = f"{DATA_MISSING}（候補の一式に入っていない）"
# 日・決まりの版・公開データの版のどれかが違うときと、その銘柄の株価がまだ無いとき
_NOT_ALIGNED = f"{DATA_MISSING}（候補の一式とそろう株価が無い）"


def _side_facts(
    session: Session,
    found: CandidateDetail | None,
    materials: PublicMaterials,
    excess: Fact,
    own: dict[str, str],
    now: datetime,
) -> tuple[Fact, ...]:
    item = segment_item(found, Segment.ROTATION)
    return (
        excess,
        *condition_facts(item, Segment.ROTATION, materials, own),
        *company_facts(materials),
        *financial_facts(session, materials, now),
    )


def _held_prices(
    session: Session,
    ticker: str,
    found: CandidateDetail | None,
    materials: PublicMaterials,
    set_day: date | None,
    data_id: str | None,
) -> tuple[Fact, dict[str, str]]:
    """A の（指数に対する上昇率, 端末の株価だけで決めた条件）。一式に行があれば、条件は一式のものを使う。"""
    item = segment_item(found, Segment.ROTATION)
    if item is not None and item.trade_date is not None:
        return excess_return_fact(item.rank, item.trade_date), {}
    if set_day is None:
        return excess_return_fact(None, None, _NOT_IN_SET), {}
    rank = held_rotation_value(session, ticker, data_id=data_id)
    if rank is None:
        return excess_return_fact(None, None, _NOT_ALIGNED), {}
    return excess_return_fact(rank, set_day), price_verdicts(materials.price)


def collect_compare_source(
    session: Session,
    held: StoredInstrument,
    other: CandidateDetail,
    *,
    now: datetime,
    data_id: str | None,
    memos: tuple[MemoText, MemoText] | None = None,
) -> CompareSource:
    """持っている rotation の個別株 `held`（A）と、持っていない個別株 `other`（B）の材料。`now` は naive UTC。

    `data_id` は端末が今使っている公開データの版（PC では None＝照らさない）。`memos` は A と B の両方にある
    ときの新しい 1 件ずつ（自分の売買の値が無いことは呼ぶ側で確かめてある）。
    """
    today = to_new_york(now).date()
    set_day = set_trade_date(session)
    risk_days = load_settings(session).earnings_risk_days
    found = load_candidate(session, held.ticker, today=today, risk_days=risk_days)
    a_materials = load_public_materials(session, held.ticker)
    b_materials = load_public_materials(session, other.ticker)
    a_excess, own = _held_prices(session, held.ticker, found, a_materials, set_day, data_id)
    b_item = segment_item(other, Segment.ROTATION)
    b_rank = None if b_item is None else b_item.rank
    b_day = None if b_item is None else b_item.trade_date
    a_memo, b_memo = memos or (None, None)
    return CompareSource(
        basis_date=set_day or today,
        a=CompareSide(
            held.ticker,
            public_name(session, held),
            _side_facts(session, found, a_materials, a_excess, own, now),
            a_memo,
        ),
        b=CompareSide(
            other.ticker,
            other.name,
            _side_facts(
                session,
                other,
                b_materials,
                excess_return_fact(b_rank, b_day, _NOT_IN_SET),
                {},
                now,
            ),
            b_memo,
        ),
        notes=(
            CONDITIONS_NOTE,
            *(f"A の{note}" for note in period_notes(a_materials)),
            *(f"B の{note}" for note in period_notes(b_materials)),
        ),
        basis_period_end=a_materials.company.basis_period_end,
    )
