"""基本状態の判定と、出すセクションの並び。HOME_SCREEN.md 2章。

状態 × セクションの表示可否と順序をここに閉じ込め、テンプレート側には基本状態による分岐を
一切書かない。条件式が散ると、状態の組み合わせが静かに壊れる。
"""

from dataclasses import dataclass
from enum import StrEnum

from src.domain.types import PortfolioSnapshot


class BaseState(StrEnum):
    """基本状態。1つだけ選ぶ。"""

    LOADING = "loading"
    EMPTY = "empty"
    ERROR = "error"
    NORMAL = "normal"


@dataclass(frozen=True)
class ScreenState:
    base: BaseState


class Section(StrEnum):
    """画面に置くセクション。値がそのまま partial のファイル名になる。"""

    SKELETON = "skeleton"
    EMPTY_CARD = "empty_card"
    ERROR_CARD = "error_card"
    LAST_VALUES_CARD = "last_values_card"
    ACTIONS_CARD = "actions_card"
    ASK_CARD = "ask_card"
    UNDECIDED_CARD = "undecided_card"
    RULE_CHANGES = "rule_changes"
    HOLDINGS = "holdings"
    SOURCE_FOOTER = "source_footer"

    @property
    def template(self) -> str:
        return f"partials/{self.value}.html"


_TAIL: tuple[Section, ...] = (
    Section.HOLDINGS,
    Section.SOURCE_FOOTER,
)


def resolve_screen_state(snapshot: PortfolioSnapshot) -> ScreenState:
    """基本状態を1つ決める。上から順に見て、最初に当てはまったものを採る。

    仕様 2-1 の表は loading / empty / error / normal の順に並ぶが、
    empty の条件が「取得に成功したうえで保有0件」なので、実装では
    先に「取得に成功したか」を見る。結果は表と同じになる。
    """
    if snapshot.is_loading:
        return ScreenState(BaseState.LOADING)

    if not snapshot.base_data_readable:
        return ScreenState(BaseState.ERROR)

    if not snapshot.holdings:
        return ScreenState(BaseState.EMPTY)

    return ScreenState(BaseState.NORMAL)


def sections_for(
    state: ScreenState,
    *,
    has_previous_values: bool,
    has_undecided: bool = False,
    has_ask: bool = False,
) -> tuple[Section, ...]:
    """出すセクションを順番どおりに返す。

    normal は「行動 → AI に聞くとよい場面・まだ判定できていないもの（あるときだけ）→
    前回からの変化 → 根拠となる数値」の順（CLAUDE.md の表示順序）。
    ⚠ 変更の記録は0件でも節を出す（設計 10-1・2026-08-28 裁定）。節ごと消すと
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

    head: list[Section] = [Section.ACTIONS_CARD]
    if has_ask:
        head.append(Section.ASK_CARD)
    if has_undecided:
        head.append(Section.UNDECIDED_CARD)
    head.append(Section.RULE_CHANGES)
    return (*head, *_TAIL)
