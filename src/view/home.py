"""画面の組み立て。

計算はすべて `src.domain` が行う。ここではその結果を、テンプレートがそのまま
出せる表示用データクラス（`src.view.sections`）へ詰め替えるだけにする。
数値の文字列化は `src.view.format`、状態表示は `src.view.badge` を必ず通す。
テンプレート側には基本状態による分岐を持たせないため、出し分けもここで行う。
"""

from dataclasses import dataclass

from src.analysis.segments import Segment
from src.domain.clock import today_jst
from src.domain.labels import SEGMENT_LABEL, SIGNAL_KIND_LABEL, second_rotation_notice
from src.domain.overall_status import overall_status
from src.domain.screen_state import (
    BaseState,
    ScreenState,
    Section,
    resolve_screen_state,
    sections_for,
)
from src.domain.signal_board import SignalBoard, build_board
from src.domain.types import (
    Holding,
    PortfolioSnapshot,
)
from src.market.candidate_list import CandidateCounts
from src.storage.ask_scenes import AskReason, AskScene
from src.storage.rule_changes_repo import StoredRuleChange
from src.view import format as fmt
from src.view.badge import Status, StatusBadge
from src.view.common import HomeCommon
from src.view.entry_values import (
    entry_date_value,
    entry_price_value,
    pct_from_entry_value,
)
from src.view.industry import industry_lines
from src.view.nav import build_nav
from src.view.performance import BRAKE_BEHIND_TEXT
from src.view.rule_changes import RuleChangeRowView, build_rule_change_rows
from src.view.sections import (
    ActionRowView,
    ActionsCardView,
    AskCardView,
    AskRowView,
    EmptyCardView,
    ErrorCardView,
    HoldingCardView,
    LastValuesView,
    LinkView,
    NavItem,
    SourceFooterView,
    SummaryView,
    UndecidedCardView,
    UndecidedRowView,
)
from src.view.signal_text import (
    MAX_SENTENCE,
    action_badge,
    action_text,
    headline,
    sell_lines_note,
    undecided_text,
)

# ホームは直近だけ出す。全件は資料室で読む（設計書 6-3）
HOME_RULE_CHANGE_LIMIT = 3


@dataclass(frozen=True)
class HoldingGroupView:
    """保有銘柄の組（3 つの枠）。色以外の手掛かりの1つ（設計書6.2章）。

    組ごとに見出しを置くことで、色を見なくても区分が分かるようにする。
    """

    label: str
    count_text: str
    note: str
    cards: tuple[HoldingCardView, ...]
    # 乗換戦略が 2 つ以上あるときの注意
    notice: str | None = None


@dataclass(frozen=True)
class RuleChangesView:
    """運用ルールが動いた記録。ホームには直近だけを出す。

    ⚠ rows が空でも節は必ず出す（設計 10-1・2026-08-28 裁定）。
    節ごと消すと「まだ記録が無い」のか「壊れている」のかが画面から分からない。
    「読めなかった」は error_text、「まだ無い」は empty_text で言い分ける
    ——この2つを混ぜない。
    """

    rows: tuple[RuleChangeRowView, ...]
    all_path: str
    error_text: str | None = None
    empty_text: str | None = None


@dataclass(frozen=True)
class HomeView:
    state: ScreenState
    sections: tuple[Section, ...]
    nav: tuple[NavItem, ...]
    updated_at_text: str | None
    is_sample: bool
    actions: ActionsCardView | None = None
    ask: AskCardView | None = None
    undecided: UndecidedCardView | None = None
    holdings: tuple[HoldingCardView, ...] = ()
    error: ErrorCardView | None = None
    last_values: LastValuesView | None = None
    empty: EmptyCardView | None = None
    footer: SourceFooterView | None = None
    holding_groups: tuple[HoldingGroupView, ...] = ()
    rule_changes: RuleChangesView | None = None
    # 乗換の直近の売買が VTI に負けているときだけの 1 行（成績の画面への行き先）
    brake_text: str | None = None
    # 持っている銘柄の、同じ業種の組（保有銘柄の見出しの下）
    industry_lines: tuple[str, ...] = ()


def build_home(
    snapshot: PortfolioSnapshot,
    *,
    current_path: str = "/",
    rule_changes: tuple[StoredRuleChange, ...] | None = (),
    brake_behind: bool = False,
    candidates: CandidateCounts | None = None,
    ask_scenes: tuple[AskScene, ...] = (),
) -> HomeView:
    """`candidates` の None は「候補の一式を読めない」。`ask_scenes` が空なら、その節ごと出さない。"""
    state = resolve_screen_state(snapshot)
    changes = _rule_changes_view(rule_changes)
    board = None
    if state.base is BaseState.NORMAL:
        expected_day = snapshot.expected_day or snapshot.today or today_jst()
        board = build_board(snapshot.holdings, expected_day=expected_day)
    sections = sections_for(
        state,
        has_previous_values=snapshot.previous is not None,
        has_undecided=board is not None and bool(board.undecided),
        has_ask=bool(ask_scenes),
    )
    # loading では数値を一切出さない。最終更新の日時も出さない
    # （まだ読み込んでいるのに「いつ時点か」を言い切れないため）
    show_updated_at = state.base is not BaseState.LOADING
    common: HomeCommon = {
        "state": state,
        "sections": sections,
        "nav": build_nav(current_path),
        "updated_at_text": (
            fmt.ymd_hm(snapshot.updated_at)
            if show_updated_at and snapshot.updated_at
            else None
        ),
        "is_sample": snapshot.is_sample,
    }
    brake_text = BRAKE_BEHIND_TEXT if brake_behind else None

    if state.base is BaseState.LOADING:
        return HomeView(**common)
    if state.base is BaseState.EMPTY:
        return HomeView(**common, empty=_empty_card(), rule_changes=changes, brake_text=brake_text)
    if state.base is BaseState.ERROR:
        return HomeView(
            **common,
            error=_error_card(snapshot),
            last_values=_last_values(snapshot),
            rule_changes=changes,
        )

    assert board is not None  # ここに来るのは normal だけ
    cards = _holding_cards(snapshot)
    return HomeView(
        **common,
        brake_text=brake_text,
        actions=_actions_card(board, candidates),
        ask=AskCardView(tuple(_ask_row(scene) for scene in ask_scenes)) if ask_scenes else None,
        industry_lines=industry_lines(snapshot.same_industry),
        undecided=_undecided_card(snapshot, board) if board.undecided else None,
        holdings=cards,
        holding_groups=_holding_groups(snapshot, cards),
        footer=_footer(snapshot),
        rule_changes=changes,
    )


# --- empty / error / 前回値 ---------------------------------------------------


def _empty_card() -> EmptyCardView:
    return EmptyCardView(
        message="保有銘柄がまだ登録されていません。",
        action_label="銘柄を登録する",
    )


def _error_card(snapshot: PortfolioSnapshot) -> ErrorCardView:
    no_previous_note = None
    if snapshot.previous is None:
        no_previous_note = "前回の正常なデータがありません"
    return ErrorCardView(
        message="データを取得できませんでした。",
        items=snapshot.error_unavailable_items,
        no_previous_note=no_previous_note,
    )


def _last_values(snapshot: PortfolioSnapshot) -> LastValuesView | None:
    if snapshot.previous is None:
        return None
    return LastValuesView(as_of_text=fmt.ymd_hm(snapshot.previous.as_of))


# --- 今日の合図 / まだ判定できていないもの ---------------------------------------


def _candidates_text(counts: CandidateCounts | None) -> str:
    if counts is None:
        return "? 候補のデータを読めません（更新を待っています）"
    return (
        f"条件がそろった候補 乗換 {counts.rotation}・育成 {counts.multibagger} 銘柄"
        f"（{fmt.slash_day(counts.trade_date)} の引け）"
    )


def _actions_card(board: SignalBoard, candidates: CandidateCounts | None) -> ActionsCardView:
    rows: list[ActionRowView] = []
    for action in board.actions:
        text = action_text(action)
        rows.append(
            ActionRowView(
                badge=action_badge(action),
                what=text.what,
                next_step=text.next_step,
                reason=text.reason,
                note=text.note,
                href=f"/holdings/{action.ticker}",
                guide_href=f"/signals/{action.event.kind.value}",
            )
        )
    if not rows:
        return ActionsCardView(rows=(), message=headline(board), candidates_text=_candidates_text(candidates))
    return ActionsCardView(
        rows=tuple(rows),
        count_badge=StatusBadge(Status.CAUTION, f"{len(rows)} 件"),
        message=sell_lines_note(board),
        candidates_text=_candidates_text(candidates),
    )


def _ask_row(scene: AskScene) -> AskRowView:
    """場面の文（1 つ 40 字以内）と、その場面を済ませる画面へのリンク。"""
    base = f"/holdings/{scene.ticker}"
    if scene.reason is AskReason.THESIS:
        return AskRowView(f"{scene.ticker}：仮説が未設定です", LinkView("仮説を作る ▸", f"{base}/thesis"))
    if scene.reason is AskReason.SIGNAL:
        names = "・".join(SIGNAL_KIND_LABEL[kind] for kind in scene.kinds)
        text = f"{scene.ticker}：「{names}」の合図を、まだ聞いていません"
        if len(text) > MAX_SENTENCE:
            text = f"{scene.ticker}：見直しの合図を、まだ聞いていません"
    else:
        text = f"{scene.ticker}：今の決算を、まだ聞いていません"
    return AskRowView(text, LinkView("AI に聞く ▸", f"{base}/prompt"))


def _undecided_card(snapshot: PortfolioSnapshot, board: SignalBoard) -> UndecidedCardView:
    holdings = {holding.ticker: holding for holding in snapshot.holdings}
    rows: list[UndecidedRowView] = []
    for item in board.undecided:
        holding = holdings[item.ticker]
        signals = holding.signals
        text = undecided_text(
            item, trade_date=None if signals is None else signals.trade_date
        )
        edit_path = None
        if text.needs_edit and holding.instrument_id is not None:
            edit_path = f"/settings/instruments/{holding.instrument_id}/edit"
        rows.append(UndecidedRowView(text=text.text, note=text.note, edit_path=edit_path))
    tickers = len({item.ticker for item in board.undecided})
    return UndecidedCardView(
        count_badge=StatusBadge(Status.MISSING, f"{tickers}銘柄"),
        rows=tuple(rows),
    )


def _rule_changes_view(
    stored: tuple[StoredRuleChange, ...] | None,
) -> RuleChangesView:
    """引数の None は「読めなかった」。空タプルは「まだ記録が無い」。

    ⚠ **戻り値は必ず返す**（節は常に出すため。設計 10-1）。

    ⚠ どちらの場合も節は出す（設計 10-1・2026-08-28 裁定）。黙って消すと、
    記録が無いのか壊れているのかが画面から分からなくなる。
    言い分けは error_text（読めなかった）と empty_text（まだ無い）で行う。
    """
    if stored is None:
        return RuleChangesView(
            rows=(),
            all_path="/settings",
            error_text="変更の記録を読み込めませんでした。",
        )
    if not stored:
        return RuleChangesView(
            rows=(), all_path="/settings", empty_text="変更の記録なし"
        )
    return RuleChangesView(
        rows=build_rule_change_rows(stored), all_path="/settings"
    )


# --- 保有銘柄カード -------------------------------------------------------------


def _basis_text(holding: Holding) -> str:
    """カードの値が、いつの引けのものか。"""
    signals = holding.signals
    if signals is None or signals.trade_date is None:
        return "まだ判定していません"
    return f"{fmt.month_day(signals.trade_date)}の引け"


def _last_analyzed_text(holding: Holding) -> str:
    if holding.analysis and holding.analysis.last_analyzed:
        return f"最終分析 {fmt.ymd(holding.analysis.last_analyzed)}"
    return "最終分析 未実施"


def _thesis_text(holding: Holding) -> str | None:
    if holding.analysis and holding.analysis.thesis:
        return f"投資仮説：{holding.analysis.thesis}"
    return None


def _summary(holding: Holding) -> SummaryView:
    analysis = holding.analysis
    needs_reanalysis = analysis is None or analysis.last_analyzed is None
    body = analysis.summary if analysis and analysis.summary else "要約はまだありません。"
    thesis_label = (
        f"投資仮説：{analysis.thesis}" if analysis and analysis.thesis else None
    )
    caution_label = (
        f"注意度：{analysis.caution_level}"
        if analysis and analysis.caution_level
        else None
    )
    if analysis and analysis.last_analyzed:
        footnote = f"最終分析 {fmt.ymd(analysis.last_analyzed)} ／ 判断はユーザーが行ってください"
    else:
        footnote = "最終分析 未実施 ／ 判断はユーザーが行ってください"
    return SummaryView(
        body=body,
        thesis_label=thesis_label,
        caution_label=caution_label,
        footnote=footnote,
        needs_reanalysis=needs_reanalysis,
    )


def _holding_card(holding: Holding) -> HoldingCardView:
    return HoldingCardView(
        ticker=holding.ticker,
        name=holding.name,
        segment_token=holding.segment.value,
        category_label=holding.category_label,
        entry_date=entry_date_value(holding),
        entry_price=entry_price_value(holding),
        pct=pct_from_entry_value(holding),
        overall=overall_status(holding),
        basis_text=_basis_text(holding),
        last_analyzed_text=_last_analyzed_text(holding),
        thesis_text=_thesis_text(holding),
        summary=_summary(holding),
    )


def _holding_cards(snapshot: PortfolioSnapshot) -> tuple[HoldingCardView, ...]:
    return tuple(_holding_card(holding) for holding in snapshot.holdings)


# 組の定義。ラベルと注記は表示専用で、判定には使わない
_GROUPS: tuple[tuple[Segment, str, str], ...] = (
    (Segment.CORE, SEGMENT_LABEL[Segment.CORE], "長期で持つ銘柄"),
    (Segment.ROTATION, SEGMENT_LABEL[Segment.ROTATION], "乗り換えて増やす銘柄"),
    (Segment.MULTIBAGGER, SEGMENT_LABEL[Segment.MULTIBAGGER], "育つのを待つ銘柄"),
)


def _holding_groups(
    snapshot: PortfolioSnapshot, cards: tuple[HoldingCardView, ...]
) -> tuple[HoldingGroupView, ...]:
    """カードを 3 つの枠の組へ分ける。組の中は並べ替えない。

    0件の組は出さない。見出しだけが残ると「あるはずのものが無い」と読めるため。
    """
    by_ticker = {holding.ticker: holding for holding in snapshot.holdings}

    # _GROUPS は Segment の値を手書きで並べた並行リスト。ここで
    # 網羅性を確かめないと、_GROUPS に無い枠のカードが下のループで
    # 無言で捨てられる（枠が増えたときにホーム画面から銘柄が消える）。
    known_segments = {segment for segment, *_ in _GROUPS}
    missing_segments = {holding.segment for holding in snapshot.holdings} - known_segments
    if missing_segments:
        missing_text = ", ".join(sorted(s.value for s in missing_segments))
        raise ValueError(
            f"_GROUPS が網羅していない枠がある: {missing_text}"
            "（_holding_groups に組の定義を追加すること）"
        )

    groups: list[HoldingGroupView] = []
    for segment, label, note in _GROUPS:
        members = tuple(
            card for card in cards if by_ticker[card.ticker].segment is segment
        )
        if not members:
            continue
        groups.append(
            HoldingGroupView(
                label=label,
                count_text=f"{len(members)}件",
                note=note,
                cards=members,
                notice=second_rotation_notice(len(members))
                if segment is Segment.ROTATION and len(members) >= 2
                else None,
            )
        )
    return tuple(groups)


# --- フッタ --------------------------------------------------------------------


def _footer(snapshot: PortfolioSnapshot) -> SourceFooterView:
    trade_dates = [
        h.signals.trade_date
        for h in snapshot.holdings
        if h.signals is not None and h.signals.trade_date is not None
    ]
    first_line = (
        f"株価の基準日 {fmt.ymd(max(trade_dates))}"
        if trade_dates
        else "株価の基準日：まだありません"
    )

    lines = [
        first_line,
        "株価：Twelve Data ／ 財務：SEC",
        "買値：SBI証券の約定を入力した値（約定でない値には「参考」を付けています）",
    ]
    if snapshot.is_sample:
        lines.append("すべて架空のサンプルデータです。注文機能はありません。")
    return SourceFooterView(lines=tuple(lines))
