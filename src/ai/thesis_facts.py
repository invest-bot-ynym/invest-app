"""仮説の下書きの本文に載せる事実を集める（DB → `ThesisSource`。作り直し③ 設計 11-2・15 章）。

⚠ 3 社へ渡る文になる。読むのは公開の値（会社の材料と財務）だけで、株価から出した値・買値・買った日・
判定の記録・4 欄は読まない。事実の書き方は、持っている銘柄の本文（`src/ai/facts.py`）と同じ。
"""

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal

from sqlalchemy.orm import Session

from src.ai.facts import (
    EARNING_KEYS,
    company_facts,
    financial_facts,
    is_etf,
    period_notes,
    public_name,
    watch_texts,
)
from src.ai.memos import MemoText
from src.ai.prompt import DATA_MISSING, Fact
from src.ai.thesis_prompt import ThesisSource
from src.analysis.thesis_checks import ThesisNumbers, ThesisType
from src.market.holding_materials import PublicMaterials, load_public_materials
from src.market.thesis_inputs import numbers_of
from src.market.us_market_time import to_new_york
from src.storage.instruments_repo import StoredInstrument
from src.view import format as fmt

# 会社の材料の事実のうち、伸びを読むのに使うもの（この順に載せる。配当の事実は載せない）
_COMPANY_KEYS = (
    "revenue_growth",
    "gross_profit_growth",
    "gross_margin",
    "margin_move",
    "gross_profit_to_assets",
    "share_change",
    "asset_profit_gap",
)


def _numbers(materials: PublicMaterials) -> ThesisNumbers | None:
    return None if materials.row is None else numbers_of(materials.row)


def current_numbers(session: Session, instrument: StoredInstrument) -> ThesisNumbers | None:
    """今の会社の材料の数字。会社の材料が無ければ None。"""
    return _numbers(load_public_materials(session, instrument.ticker))


def _prior_growth_fact(materials: PublicMaterials) -> Fact:
    # 期末は直近の四半期のものしか持っていないので、基準の時点は添えない
    text = None if materials.row is None else materials.row.revenue_growth_prior
    value = DATA_MISSING if text is None else fmt.signed_percent(Decimal(text) * 100)
    return Fact(
        "revenue_growth_prior", "1 つ前の四半期の売上の伸び（前の年の同じ四半期との比べ）", value
    )


def _watch_lines(numbers: ThesisNumbers | None) -> tuple[str, ...]:
    """今の数字を、置いた時と今の両方として渡した文（採る前に、何を見張ることになるかを示す）。"""
    return () if numbers is None else watch_texts(numbers, numbers, values=ThesisType())


def collect_thesis_source(
    session: Session, instrument: StoredInstrument, *, now: datetime, memos: Sequence[MemoText]
) -> ThesisSource:
    """個別株 1 つの、仮説の下書きの材料。ETF は `ValueError`。`now` は naive UTC。"""
    if is_etf(session, instrument):
        raise ValueError("ETF に仮説は置かない")
    materials = load_public_materials(session, instrument.ticker)
    company = {fact.key: fact for fact in company_facts(materials)}
    growth, *others = (company[key] for key in _COMPANY_KEYS)
    return ThesisSource(
        ticker=instrument.ticker,
        name=public_name(session, instrument),
        basis_date=materials.day or to_new_york(now).date(),
        watch_lines=_watch_lines(_numbers(materials)),
        facts=(
            growth,
            _prior_growth_fact(materials),
            *others,
            # 仮説の下書きには、稼ぐ力と借金を入れない（見張れる数字に無い）
            *(f for f in financial_facts(session, materials, now) if f.key not in EARNING_KEYS),
        ),
        memos=tuple(memos),
        notes=period_notes(materials),
        basis_period_end=materials.company.basis_period_end,
    )
