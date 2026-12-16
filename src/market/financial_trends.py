"""業績推移を DB から組む（3d-3 Task 2。計画 2026-09-24-3d3-financial-trends.md）。

`src/scoring/fy_series.py` の純粋関数に `DbFactsProvider` と `resolve_fye_month` を
結び付けるだけで、計算ロジックはここに持たない（`scoring_run.py` と同じ役割分担）。
"""

from datetime import datetime

from sqlalchemy.orm import Session

from src.market.facts_provider import DbFactsProvider
from src.market.scoring_run import resolve_fye_month
from src.scoring.fy_series import FinancialTrends, financial_trends


def load_financial_trends(
    session: Session, *, cik: int, as_of: datetime
) -> FinancialTrends:
    """DbFactsProvider と resolve_fye_month で financial_trends を呼ぶだけ。"""
    provider = DbFactsProvider(session, cik=cik)
    fye_month = resolve_fye_month(session, cik=cik, as_of=as_of)
    return financial_trends(provider, as_of=as_of, fye_month=fye_month)
