"""年度ごとの業績と、稼ぐ力と借金を DB から組む（計画 2026-09-24-3d3-financial-trends.md・設計 29 章）。

`src/scoring/fy_series.py`・`src/scoring/earning_power.py` の純粋関数に、`DbFactsProvider` と
`resolve_fye_month` を結び付けるだけで、計算ロジックはここに持たない。
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.market.facts_provider import DbFactsProvider
from src.market.financial_inputs import resolve_fye_month
from src.scoring.earning_power import EarningPower, earning_power
from src.scoring.fy_series import FinancialTrends, financial_trends
from src.scoring.point_in_time import CandidateFact
from src.storage.models import SecCompanyInfo


@dataclass(frozen=True)
class CompanyYears:
    trends: FinancialTrends
    earning: EarningPower


class _OneRead:
    """同じ項目を 2 度読まない Provider（1 回の組み立ての間だけ使う。端末の中の読み込みは遅い）。"""

    def __init__(self, provider: DbFactsProvider) -> None:
        self._provider = provider
        self._read: dict[tuple[str, str, str], list[CandidateFact]] = {}

    def candidates(self, *, taxonomy: str, tag: str, unit: str) -> list[CandidateFact]:
        key = (taxonomy, tag, unit)
        if key not in self._read:
            self._read[key] = self._provider.candidates(taxonomy=taxonomy, tag=tag, unit=unit)
        return self._read[key]


def load_company_years(session: Session, *, cik: int, as_of: datetime) -> CompanyYears:
    provider = _OneRead(DbFactsProvider(session, cik=cik))
    fye_month = resolve_fye_month(session, cik=cik, as_of=as_of)
    sic = session.scalar(select(SecCompanyInfo.sic).where(SecCompanyInfo.cik == cik))
    return CompanyYears(
        trends=financial_trends(provider, as_of=as_of, fye_month=fye_month),
        earning=earning_power(provider, as_of=as_of, fye_month=fye_month, sic=sic),
    )
