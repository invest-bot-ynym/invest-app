"""基本状態の判定と、出すセクションの並び。HOME_SCREEN.md 2章。

画面の状態は「基本状態」と「欠損フラグ」の2つで決まる。排他的な5種類ではない。
「要確認0件」と「一部データ欠損」は同時に起こりうるため、1つの軸に押し込むと
組み合わせが表現できない。

2-5 の表と 2-6 の順序をここに閉じ込め、テンプレート側には基本状態による分岐を
一切書かない。条件式が散ると、状態の組み合わせが静かに壊れる。
"""

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from src.domain.types import Classification, Holding, PortfolioSnapshot


class BaseState(StrEnum):
    """基本状態。1つだけ選ぶ。"""

    LOADING = "loading"
    EMPTY = "empty"
    ERROR = "error"
    ZERO = "zero"
    NORMAL = "normal"


@dataclass(frozen=True)
class ScreenState:
    """基本状態 ＋ 欠損フラグ。

    has_missing_data は normal / zero のときだけ意味を持つ。
    empty / error / loading ではそもそも数値を出さないため使わない。
    """

    base: BaseState
    has_missing_data: bool


class Section(StrEnum):
    """画面に置くセクション。値がそのまま partial のファイル名になる。"""

    SKELETON = "skeleton"
    EMPTY_CARD = "empty_card"
    ERROR_CARD = "error_card"
    LAST_VALUES_CARD = "last_values_card"
    MISSING_CARD = "missing_card"
    ALERTS_CARD = "alerts_card"
    ZERO_CARD = "zero_card"
    RULE_CHANGES = "rule_changes"
    ASSET_SUMMARY = "asset_summary"
    SATELLITE_CAPACITY = "satellite_capacity"
    CORE_DIVIDEND = "core_dividend"
    HOLDINGS = "holdings"
    SOURCE_FOOTER = "source_footer"

    @property
    def template(self) -> str:
        return f"partials/{self.value}.html"


@dataclass(frozen=True)
class MissingItem:
    """不足項目カードに出す1行。"""

    ticker: str | None
    description: str


_TAIL: tuple[Section, ...] = (
    Section.ASSET_SUMMARY,
    Section.SATELLITE_CAPACITY,
    Section.CORE_DIVIDEND,
    Section.HOLDINGS,
    Section.SOURCE_FOOTER,
)


def _holding_missing_items(holding: Holding) -> list[MissingItem]:
    items: list[MissingItem] = []
    ticker = holding.ticker

    if holding.quantity is None:
        items.append(MissingItem(ticker, f"{ticker} 保有数量が未登録です"))
    if holding.average_cost is None:
        items.append(MissingItem(ticker, f"{ticker} 取得単価が未登録です"))
    elif holding.average_cost < 0 or (
        holding.quantity is not None and holding.quantity * holding.average_cost < 0
    ):
        items.append(MissingItem(ticker, f"{ticker} 取得金額が不正な値です"))
    if holding.price is None:
        items.append(MissingItem(ticker, f"{ticker} 株価を取得できていません"))
    if holding.dividend_per_share_annual is None:
        items.append(MissingItem(ticker, f"{ticker} 1株当たり配当を取得できていません"))
    if holding.alerts is None:
        items.append(MissingItem(ticker, f"{ticker} 要確認の判定ができていません"))

    items.extend(MissingItem(ticker, note) for note in holding.missing_notes)
    return items


def collect_missing_items(snapshot: PortfolioSnapshot) -> tuple[MissingItem, ...]:
    """欠損している項目を集める。normal / zero のときだけ意味を持つ。"""
    items: list[MissingItem] = []
    for holding in snapshot.holdings:
        items.extend(_holding_missing_items(holding))
    return tuple(items)


def resolve_screen_state(snapshot: PortfolioSnapshot) -> ScreenState:
    """基本状態を1つ決める。上から順に見て、最初に当てはまったものを採る。

    仕様 2-1 の表は loading / empty / error / zero / normal の順に並ぶが、
    empty の条件が「取得に成功したうえで保有0件」なので、実装では
    先に「取得に成功したか」を見る。結果は表と同じになる。
    """
    if snapshot.is_loading:
        return ScreenState(BaseState.LOADING, False)

    if not snapshot.base_data_readable:
        return ScreenState(BaseState.ERROR, False)

    if not snapshot.holdings:
        return ScreenState(BaseState.EMPTY, False)

    has_missing = bool(collect_missing_items(snapshot))
    all_judged = all(h.alerts is not None for h in snapshot.holdings)
    alert_count = sum(len(h.alerts or ()) for h in snapshot.holdings)

    if all_judged and alert_count == 0:
        return ScreenState(BaseState.ZERO, has_missing)
    return ScreenState(BaseState.NORMAL, has_missing)


def sections_for(
    state: ScreenState,
    *,
    has_previous_values: bool,
) -> tuple[Section, ...]:
    """出すセクションを順番どおりに返す。仕様 2-5 の表と 2-6 の順序が正。

    運用ルールの変更の記録は「注意点」の次、「根拠となる数値」の前に置く
    （CLAUDE.md の表示順序 4）。
    ⚠ 記録が0件でも節は出す（設計 10-1・2026-08-28 裁定）。節ごと消すと
    「まだ無い」のか「読めなかった」のかが画面から分からなくなるため、
    view 側が empty_text / error_text で言い分ける。
    """
    if state.base is BaseState.LOADING:
        return (Section.SKELETON,)

    if state.base is BaseState.EMPTY:
        return (Section.EMPTY_CARD, Section.RULE_CHANGES)

    if state.base is BaseState.ERROR:
        tail = (Section.RULE_CHANGES,)
        if has_previous_values:
            return (Section.ERROR_CARD, *tail, Section.LAST_VALUES_CARD)
        return (Section.ERROR_CARD, *tail)

    head: list[Section] = []
    if state.has_missing_data:
        # 欠損は、その下に並ぶ数値すべての信頼性に関わるので先に置く
        head.append(Section.MISSING_CARD)
    head.append(
        Section.ZERO_CARD if state.base is BaseState.ZERO else Section.ALERTS_CARD
    )
    head.append(Section.RULE_CHANGES)
    return (*head, *_TAIL)


def satellite_cost_basis(holding: Holding) -> Decimal | None:
    """サテライト銘柄の取得金額。コア銘柄には上限がないので None を返す。"""
    if holding.classification is not Classification.SATELLITE:
        return None
    if holding.quantity is None or holding.average_cost is None:
        return None
    return holding.quantity * holding.average_cost
