"""保有詳細 `/holdings/{ticker}` の汎用の銘柄詳細の組み立て（3d-3 Task 5。
計画 `docs/plans/2026-09-24-3d3-financial-trends.md`）。

対象は乗換戦略以外の保有（CORE・育成戦略）。判断材料（要約・注意点など）の節は
まだ作っておらず（K6）、見出しと業績推移だけを持つ。
"""

from dataclasses import dataclass

from src.domain.labels import CLASSIFICATION_LABEL, STRATEGY_LABEL
from src.domain.types import Classification, SecurityKind
from src.storage.instruments_repo import StoredInstrument
from src.view.ai_opinions import AiOpinionsView
from src.view.financial_trends import FinancialTrendsView
from src.view.nav import build_nav
from src.view.sections import NavItem
from src.view.thesis_section import THESIS_EMPTY_TEXT, thesis_rows

MATERIALS_NOTE = "判断材料（要約・注意点など）はまだありません。"

KIND_TEXT = {
    SecurityKind.STOCK: "個別株",
    SecurityKind.ETF: "ETF",
}


@dataclass(frozen=True)
class GeneralDetailView:
    """汎用の銘柄詳細（K6）。判断材料の節は無く、`materials_note` の一文だけ出す。"""

    ticker: str
    name: str
    nav: tuple[NavItem, ...]
    kind_text: str
    classification_text: str
    materials_note: str
    financial_trends: FinancialTrendsView
    thesis_rows: tuple[tuple[str, str], ...]
    thesis_empty_text: str | None
    prompt_href: str
    ai_opinions: AiOpinionsView | None = None


def classification_text(instrument: StoredInstrument) -> str:
    if instrument.classification is Classification.CORE or instrument.strategy is None:
        return CLASSIFICATION_LABEL[instrument.classification]
    return f"{CLASSIFICATION_LABEL[instrument.classification]}（{STRATEGY_LABEL[instrument.strategy]}）"


def build_general_detail(
    instrument: StoredInstrument,
    trends: FinancialTrendsView,
    *,
    current_path: str,
    ai_opinions: AiOpinionsView | None = None,
) -> GeneralDetailView:
    """汎用の銘柄詳細を組み立てる（DB もテンプレートも触らない純粋関数）。"""
    rows = thesis_rows(instrument)
    return GeneralDetailView(
        ticker=instrument.ticker,
        name=instrument.name,
        nav=build_nav(current_path),
        kind_text=KIND_TEXT[instrument.kind],
        classification_text=classification_text(instrument),
        materials_note=MATERIALS_NOTE,
        financial_trends=trends,
        thesis_rows=rows,
        thesis_empty_text=None if rows else THESIS_EMPTY_TEXT,
        prompt_href=f"/holdings/{instrument.ticker}/prompt",
        ai_opinions=ai_opinions,
    )
