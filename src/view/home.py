"""画面の組み立て。

計算はすべて `src.domain` が行う。ここではその結果を、テンプレートがそのまま
出せる表示用データクラス（`src.view.sections`）へ詰め替えるだけにする。
数値の文字列化は `src.view.format`、状態表示は `src.view.badge` を必ず通す。
テンプレート側には基本状態による分岐を持たせないため、出し分けもここで行う。
"""

from dataclasses import dataclass

from src.domain.labels import CLASSIFICATION_LABEL
from src.domain.overall_status import overall_status, sorted_alerts
from src.domain.screen_state import (
    BaseState,
    ScreenState,
    Section,
    collect_missing_items,
    resolve_screen_state,
    sections_for,
)
from src.domain.types import (
    ALERT_LABEL,
    ALERT_STATUS,
    Classification,
    Holding,
    PortfolioSnapshot,
)
from src.storage.rule_changes_repo import StoredRuleChange
from src.view import format as fmt
from src.view.badge import Status, StatusBadge
from src.view.common import HomeCommon
from src.view.entry_values import (
    entry_date_value,
    entry_price_value,
    pct_from_entry_value,
)
from src.view.nav import build_nav
from src.view.rotation import RotationCardView
from src.view.rule_changes import RuleChangeRowView, build_rule_change_rows
from src.view.sections import (
    AlertRowView,
    AlertsCardView,
    EmptyCardView,
    ErrorCardView,
    HoldingCardView,
    LastValuesView,
    MissingCardView,
    NavItem,
    SourceFooterView,
    SummaryView,
    ZeroCardView,
)

# ホームは直近だけ出す。全件は資料室で読む（設計書 6-3）
HOME_RULE_CHANGE_LIMIT = 3


@dataclass(frozen=True)
class HoldingGroupView:
    """保有銘柄の組（コア／サテライト）。色以外の手掛かりの1つ（設計書6.2章）。

    組ごとに見出しを置くことで、色を見なくても区分が分かるようにする。
    """

    label: str
    count_text: str
    note: str
    cards: tuple[HoldingCardView, ...]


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
    alerts: AlertsCardView | None = None
    zero: ZeroCardView | None = None
    missing: MissingCardView | None = None
    holdings: tuple[HoldingCardView, ...] = ()
    error: ErrorCardView | None = None
    last_values: LastValuesView | None = None
    empty: EmptyCardView | None = None
    footer: SourceFooterView | None = None
    holding_groups: tuple[HoldingGroupView, ...] = ()
    rule_changes: RuleChangesView | None = None
    # 既存のカード群（holdings）とは別の節（G7）。既存の HoldingCardView は変えない
    rotation_cards: tuple[RotationCardView, ...] = ()


def build_home(
    snapshot: PortfolioSnapshot,
    *,
    current_path: str = "/",
    rule_changes: tuple[StoredRuleChange, ...] | None = (),
    rotation_cards: tuple[RotationCardView, ...] = (),
) -> HomeView:
    state = resolve_screen_state(snapshot)
    changes = _rule_changes_view(rule_changes)
    sections = sections_for(
        state,
        has_previous_values=snapshot.previous is not None,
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

    if state.base is BaseState.LOADING:
        return HomeView(**common)
    if state.base is BaseState.EMPTY:
        return HomeView(**common, empty=_empty_card(), rule_changes=changes)
    if state.base is BaseState.ERROR:
        return HomeView(
            **common,
            error=_error_card(snapshot),
            last_values=_last_values(snapshot),
            rule_changes=changes,
        )

    cards = _holding_cards(snapshot)
    return HomeView(
        **common,
        alerts=_alerts_card(snapshot) if state.base is BaseState.NORMAL else None,
        zero=_zero_card(snapshot) if state.base is BaseState.ZERO else None,
        missing=_missing_card(snapshot) if state.has_missing_data else None,
        holdings=cards,
        holding_groups=_holding_groups(snapshot, cards),
        footer=_footer(snapshot),
        rule_changes=changes,
        rotation_cards=rotation_cards,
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


# --- 今日の要確認 / 0件カード / 不足項目カード ------------------------------------


def _alerts_card(snapshot: PortfolioSnapshot) -> AlertsCardView:
    holdings = snapshot.holdings
    unjudged = [h for h in holdings if h.alerts is None]
    rows_alerts = sorted_alerts(holdings)

    if unjudged:
        count_text = f"? 件（{len(unjudged)}銘柄を判定できていません）"
    else:
        count_text = f"{len(rows_alerts)} 件"

    criteria_text = "ユーザーの確認が必要です"
    if snapshot.data_as_of:
        criteria_text = f"判定基準日 {fmt.ymd(snapshot.data_as_of)} ／ ユーザーの確認が必要です"

    rows = tuple(
        AlertRowView(
            badge=StatusBadge(ALERT_STATUS[alert.kind], ALERT_LABEL[alert.kind]),
            kind_label=ALERT_LABEL[alert.kind],
            ticker=alert.ticker,
            description=alert.description,
        )
        for alert in rows_alerts
    )

    unjudged_badge = None
    if unjudged:
        unjudged_badge = StatusBadge(
            Status.MISSING, f"{len(unjudged)}銘柄はまだ判定できていません"
        )

    return AlertsCardView(
        count_text=count_text,
        criteria_text=criteria_text,
        rows=rows,
        # 要確認は「人の作業が要る」＝ 琥珀。記号 ! は StatusBadge が付ける
        count_badge=StatusBadge(Status.CAUTION, count_text),
        unjudged_badge=unjudged_badge,
    )


def _zero_card(snapshot: PortfolioSnapshot) -> ZeroCardView:
    next_check_text = (
        fmt.ymd_hm(snapshot.next_auto_check) if snapshot.next_auto_check else "未定"
    )
    badge = StatusBadge(
        Status.UNCHANGED,
        f"確認が必要な項目はありません。次の自動チェックは {next_check_text} です。",
    )
    last_review_text = None
    if snapshot.last_review_date is not None and snapshot.last_review_count is not None:
        last_review_text = (
            f"前回の確認 {fmt.ymd(snapshot.last_review_date)} ／ "
            f"{snapshot.last_review_count}件を確認済み"
        )
    count_text = "0 件"
    return ZeroCardView(
        count_text=count_text,
        badge=badge,
        # 0件は「変化なし」。直書きの text-secondary は UNCHANGED の色と同じ
        count_badge=StatusBadge(Status.UNCHANGED, count_text),
        last_review_text=last_review_text,
    )


def _missing_card(snapshot: PortfolioSnapshot) -> MissingCardView:
    items = collect_missing_items(snapshot)
    count_text = f"{len(items)} 件"
    return MissingCardView(
        count_text=count_text,
        items=tuple(item.description for item in items),
        # 中身は「値そのものを取得できていない」＝ データ不足。琥珀ではない
        count_badge=StatusBadge(Status.MISSING, count_text),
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


def _alert_count_text(holding: Holding) -> str:
    if holding.alerts is None:
        return "要確認 ? 件"
    return f"要確認 {len(holding.alerts)} 件"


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
    classification_token = (
        "core" if holding.classification is Classification.CORE else "satellite"
    )
    return HoldingCardView(
        ticker=holding.ticker,
        name=holding.name,
        classification_token=classification_token,
        category_label=holding.category_label,
        entry_date=entry_date_value(holding),
        entry_price=entry_price_value(holding),
        pct=pct_from_entry_value(holding),
        overall=overall_status(holding),
        alert_count_text=_alert_count_text(holding),
        last_analyzed_text=_last_analyzed_text(holding),
        thesis_text=_thesis_text(holding),
        summary=_summary(holding),
    )


def _holding_cards(snapshot: PortfolioSnapshot) -> tuple[HoldingCardView, ...]:
    return tuple(_holding_card(holding) for holding in snapshot.holdings)


# 組の定義。ラベルと注記は表示専用で、判定には使わない
_GROUPS: tuple[tuple[Classification, str, str], ...] = (
    (Classification.CORE, CLASSIFICATION_LABEL[Classification.CORE], "長期で持つ銘柄"),
    (
        Classification.SATELLITE,
        CLASSIFICATION_LABEL[Classification.SATELLITE],
        "乗換戦略・育成戦略",
    ),
)


def _holding_groups(
    snapshot: PortfolioSnapshot, cards: tuple[HoldingCardView, ...]
) -> tuple[HoldingGroupView, ...]:
    """カードをコアとサテライトの2組へ分ける。並べ替えはしない。

    0件の組は出さない。見出しだけが残ると「あるはずのものが無い」と読めるため。
    """
    by_ticker = {holding.ticker: holding for holding in snapshot.holdings}

    # _GROUPS は Classification の値を手書きで並べた並行リスト。ここで
    # 網羅性を確かめないと、_GROUPS に無い区分のカードが下のループで
    # 無言で捨てられる（区分が増えたときにホーム画面から銘柄が消える）。
    known_classifications = {classification for classification, *_ in _GROUPS}
    missing_classifications = {
        holding.classification for holding in snapshot.holdings
    } - known_classifications
    if missing_classifications:
        missing_text = ", ".join(sorted(c.value for c in missing_classifications))
        raise ValueError(
            f"_GROUPS が網羅していない区分がある: {missing_text}"
            "（_holding_groups に組の定義を追加すること）"
        )

    groups: list[HoldingGroupView] = []
    for classification, label, note in _GROUPS:
        members = tuple(
            card
            for card in cards
            if by_ticker[card.ticker].classification is classification
        )
        if not members:
            continue
        groups.append(
            HoldingGroupView(
                label=label,
                count_text=f"{len(members)}件",
                note=note,
                cards=members,
            )
        )
    return tuple(groups)


# --- フッタ --------------------------------------------------------------------


def _footer(snapshot: PortfolioSnapshot) -> SourceFooterView:
    if snapshot.data_as_of and snapshot.updated_at:
        first_line = (
            f"データ基準日 {fmt.ymd(snapshot.data_as_of)} ／ "
            f"最終更新 {fmt.ymd_hm(snapshot.updated_at)}"
        )
    else:
        first_line = "データ基準日・最終更新：データ不足"

    lines = [
        first_line,
        "買値：SBI証券の約定を入力した値（約定でない値には「参考」を付けています）",
    ]
    if snapshot.is_sample:
        lines.append("すべて架空のサンプルデータです。注文機能はありません。")
    return SourceFooterView(lines=tuple(lines))
