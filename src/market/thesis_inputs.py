"""仮説の判定に使う値の組を、会社の材料の行から作る（作り直し③ B 部。httpx2 を読まない）。"""

from fractions import Fraction

from src.analysis.thesis_checks import ThesisNumbers
from src.storage.models import CompanyMaterials


def _ratio(text: str | None) -> Fraction | None:
    return None if text is None else Fraction(text)


def numbers_of(row: CompanyMaterials) -> ThesisNumbers:
    """売上の伸びは（1 つ前の四半期, 直近の四半期）の順。"""
    return ThesisNumbers(
        (_ratio(row.revenue_growth_prior), _ratio(row.revenue_growth)),
        _ratio(row.gross_margin),
        _ratio(row.share_change),
    )
