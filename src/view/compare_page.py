"""今の乗換の銘柄（A）と候補（B）の比べの画面 `/holdings/{ticker}/compare/{other}`（作り直し③ 設計 12-2）。

DB もテンプレートも触らない純粋関数。両方の銘柄にある材料だけを並べ、どちらが良いかは書かない。
"""

from dataclasses import dataclass

from src.ai.compare_prompt import COMPARE_PERIODS, CompareSource, shared_facts
from src.ai.prompt import Fact, shown_value
from src.domain.labels import compare_title
from src.view import format as fmt
from src.view.ai_readings import AiReadingsView
from src.view.nav import build_nav
from src.view.sections import LinkView, NavItem

NOT_SIGNAL_TEXT = "これは材料を並べただけで、乗り換えの合図ではありません"
NO_FACTS_TEXT = "? 両方にそろう材料がありません"


@dataclass(frozen=True)
class CompareRowView:
    """両方にある材料 1 つ。日の付く値は、値の後にかっこで日を添える。"""

    name: str
    a: str
    b: str


@dataclass(frozen=True)
class ComparePageView:
    """`ticker` は A の銘柄（「AI の読み」の節が使う）。"""

    ticker: str
    title: str
    nav: tuple[NavItem, ...]
    names_text: str
    basis_text: str
    not_signal_text: str
    links: tuple[LinkView, ...]
    rows: tuple[CompareRowView, ...]
    empty_text: str
    notes: tuple[str, ...]
    ai_readings: AiReadingsView


def _value(fact: Fact) -> str:
    text = shown_value(fact, COMPARE_PERIODS)
    return text if fact.as_of is None else f"{text}（{fact.as_of}）"


def build_compare_page(source: CompareSource, ai_readings: AiReadingsView) -> ComparePageView:
    a, b = source.a, source.b
    return ComparePageView(
        ticker=a.ticker,
        title=compare_title(a.ticker, b.ticker),
        nav=build_nav("/screening"),
        names_text=f"A＝{a.ticker} {a.name}・B＝{b.ticker} {b.name}",
        basis_text=f"基準日 {fmt.ymd(source.basis_date)}",
        not_signal_text=NOT_SIGNAL_TEXT,
        links=tuple(
            LinkView(f"{side.ticker} の画面へ ▸", f"/holdings/{side.ticker}") for side in (a, b)
        ),
        rows=tuple(
            CompareRowView(shared.a.name, _value(shared.a), _value(shared.b))
            for shared in shared_facts(source)
        ),
        empty_text=NO_FACTS_TEXT,
        notes=source.notes,
        ai_readings=ai_readings,
    )
