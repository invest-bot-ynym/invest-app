"""`company_materials` の 1 行を、候補の条件が読む形にする（作り直し② C 部 Task 2）。

毎日の処理（Actions）とブラウザの両方が読む。先頭の import は軽く保つ。
"""

from __future__ import annotations

from fractions import Fraction
from typing import TYPE_CHECKING

from src.analysis.candidates import CompanyFigures

if TYPE_CHECKING:
    from src.storage.models import CompanyMaterials


def _ratio(text: str | None) -> Fraction | None:
    return None if text is None else Fraction(text)


def figures_from_row(row: CompanyMaterials, *, fcf_positive: bool | None = None) -> CompanyFigures:
    """`fcf_positive` は multibagger の条件だけが使い、`company_materials` には無い。

    FCF の向きは Actions が財務の一式から決めて渡す。ブラウザでは None のまま。
    """
    return CompanyFigures(
        gross_profit_to_assets=_ratio(row.gross_profit_to_assets),
        share_change=_ratio(row.share_change),
        revenue_growth=_ratio(row.revenue_growth),
        gross_profit_growth=_ratio(row.gross_profit_growth),
        asset_profit_gap=_ratio(row.asset_profit_gap),
        fcf_coverage=_ratio(row.fcf_coverage),
        fcf_positive=fcf_positive,
        dividend_streak_years=row.dividend_streak_years,
        is_loss=row.is_loss,
    )
