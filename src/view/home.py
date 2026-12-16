"""画面の組み立て。

計算はすべて `src.domain` が行う。ここではその結果を、テンプレートがそのまま
出せる表示用データクラス（`src.view.sections`）へ詰め替えるだけにする。
数値の文字列化は `src.view.format`、状態表示は `src.view.badge` を必ず通す。
テンプレート側には基本状態による分岐を持たせないため、出し分けもここで行う。
"""

from dataclasses import dataclass
from decimal import Decimal

from src.domain.holdings_count import CountLimitLevel, holdings_count_usage
from src.domain.labels import CLASSIFICATION_LABEL, STRATEGY_LABEL
from src.domain.overall_status import overall_status, sorted_alerts
from src.domain.satellite import LimitLevel, SatelliteUsage, satellite_usage
from src.domain.screen_state import (
    BaseState,
    ScreenState,
    Section,
    collect_missing_items,
    resolve_screen_state,
    satellite_cost_basis,
    sections_for,
)
from src.domain.types import (
    ALERT_LABEL,
    ALERT_STATUS,
    Classification,
    Holding,
    PortfolioSnapshot,
)
from src.domain.valuation import (
    Aggregate,
    Completeness,
    HoldingValuation,
    aggregate,
    composition,
    total_gain_ratio,
    value_holding,
)
from src.storage.rule_changes_repo import StoredRuleChange
from src.view import format as fmt
from src.view.badge import Status, StatusBadge, missing_amount_view, signed_amount_view
from src.view.common import HomeCommon
from src.view.dividend_history import build_dividend_history
from src.view.nav import build_nav
from src.view.rotation import RotationCardView
from src.view.rule_changes import RuleChangeRowView, build_rule_change_rows
from src.view.sections import (
    AlertRowView,
    AlertsCardView,
    AmountView,
    AssetSummaryView,
    CapacityView,
    CoreDividendView,
    EmptyCardView,
    ErrorCardView,
    HoldingCardView,
    HoldingsCountView,
    LastValuesView,
    LegendItem,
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
    assets: AssetSummaryView | None = None
    capacity: CapacityView | None = None
    holdings_count: HoldingsCountView | None = None
    dividend: CoreDividendView | None = None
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

    valuations = {h.ticker: value_holding(h) for h in snapshot.holdings}
    cards = _holding_cards(snapshot, valuations)
    return HomeView(
        **common,
        alerts=_alerts_card(snapshot) if state.base is BaseState.NORMAL else None,
        zero=_zero_card(snapshot) if state.base is BaseState.ZERO else None,
        missing=_missing_card(snapshot) if state.has_missing_data else None,
        assets=_asset_summary(snapshot, valuations),
        capacity=_capacity(snapshot),
        holdings_count=_holdings_count_view(
            len(snapshot.holdings), snapshot.settings.max_holdings
        ),
        dividend=_core_dividend(snapshot, valuations),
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
    return LastValuesView(
        as_of_text=fmt.ymd_hm(snapshot.previous.as_of),
        total_value_text=fmt.money(snapshot.previous.total_value),
    )


# --- 金額の表示（合計値の欠損・暫定値を扱う） ------------------------------------


def _amount_view(
    agg: Aggregate, *, signed: bool, ratio: Decimal | None = None
) -> AmountView:
    """欠損なし → 通常表示。一部欠損 → `! 一部除外` を金額の隣に。全欠損 → 金額を出さない。"""
    # amount が None なのは completeness が UNAVAILABLE のときだけ（aggregate() の不変条件）。
    # 型でその関係を表せないので、ここで明示して以降 amount を非 None として扱う
    if agg.completeness is Completeness.UNAVAILABLE or agg.amount is None:
        missing = missing_amount_view()
        return AmountView(
            text=missing.text,
            color_token=missing.color_token,
            screen_reader_label=missing.screen_reader_label,
        )

    if signed:
        signed_view = signed_amount_view(agg.amount, ratio)
        text = signed_view.text
        color_token = signed_view.color_token
        screen_reader_label = signed_view.screen_reader_label
    else:
        text = fmt.money(agg.amount)
        color_token = "text-primary"
        screen_reader_label = text

    badge = None
    note = None
    if agg.completeness is Completeness.PARTIAL:
        badge = StatusBadge(Status.CAUTION, "一部除外")
        note = f"{agg.excluded_count}銘柄を除いた暫定値"

    return AmountView(
        text=text,
        color_token=color_token,
        screen_reader_label=screen_reader_label,
        badge=badge,
        note=note,
    )


def _bar_width(ratio: Decimal) -> str:
    """0〜100 に丸めた幅。100超は100で頭打ち（実数値は別途 ratio_text に出す）。"""
    clamped = min(max(ratio, Decimal("0")), Decimal("100"))
    return fmt.percent(clamped)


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


# --- 資産サマリー --------------------------------------------------------------


def _asset_summary(
    snapshot: PortfolioSnapshot, valuations: dict[str, HoldingValuation]
) -> AssetSummaryView:
    values = list(valuations.values())
    total_value_agg = aggregate([v.market_value for v in values])
    total_cost_agg = aggregate([v.cost_basis for v in values])
    total_gain_agg = aggregate([v.gain for v in values])
    annual_dividend_agg = aggregate([v.annual_dividend for v in values])

    # 率の算出は domain 側の役目。ここでは計算しない
    gain_ratio = total_gain_ratio(total_gain_agg, total_cost_agg)

    comp = composition(snapshot.holdings)
    core_legend = satellite_legend = None
    # ratio が非 None のときは completeness が COMPLETE で、amount も非 None
    # （composition() の不変条件）。型でその関係を表せないので、ここで明示する
    if (
        comp.core_ratio is not None
        and comp.satellite_ratio is not None
        and comp.core.amount is not None
        and comp.satellite.amount is not None
    ):
        core_legend = LegendItem(
            color_token="core",
            label=f"{CLASSIFICATION_LABEL[Classification.CORE]} {fmt.percent(comp.core_ratio)}",
            amount_text=fmt.money(comp.core.amount),
            width_percent=_bar_width(comp.core_ratio),
        )
        satellite_legend = LegendItem(
            color_token="satellite",
            label=(
                f"{CLASSIFICATION_LABEL[Classification.SATELLITE]} "
                f"{fmt.percent(comp.satellite_ratio)}"
            ),
            amount_text=fmt.money(comp.satellite.amount),
            width_percent=_bar_width(comp.satellite_ratio),
        )

    return AssetSummaryView(
        total_value=_amount_view(total_value_agg, signed=False),
        total_gain=_amount_view(total_gain_agg, signed=True, ratio=gain_ratio),
        annual_dividend=_amount_view(annual_dividend_agg, signed=False),
        dividend_basis_note="直近配当×保有数量",
        core=core_legend,
        satellite=satellite_legend,
    )


# --- サテライト余力 ------------------------------------------------------------


def _capacity_view(
    usage: SatelliteUsage,
    cost: Decimal | None,
    limit: Decimal,
    ticker: str,
    *,
    include_usage_text: bool,
    include_note: bool,
    strategy_label: str | None = None,
) -> CapacityView:
    warning = None
    if usage.available:
        if usage.level is LimitLevel.APPROACHING:
            warning = StatusBadge(Status.CAUTION, "上限に近づいています")
        elif usage.level is LimitLevel.EXCEEDED:
            warning = StatusBadge(Status.WORSENED, "上限を超えています")

    # available が真のときは ratio・remaining も非 None（satellite_usage() の不変条件）。
    # 型でその関係を表せないので、ここで明示する
    ratio_text = (
        fmt.percent(usage.ratio)
        if usage.available and usage.ratio is not None
        else missing_amount_view().text
    )
    remaining_text = (
        fmt.money(usage.remaining)
        if usage.available and usage.remaining is not None
        else None
    )

    usage_text = None
    if include_usage_text and usage.available and cost is not None:
        usage_text = f"{fmt.money(cost)} / 上限 {fmt.money(limit)}"

    note = None
    if include_note:
        # 上限は戦略ごとに違う（乗換戦略／育成戦略）。どの銘柄のどの戦略の上限かを
        # 言わないと「戦略運用の全銘柄が一律 $X まで」と誤読される（設計書 2-3）。
        # サテライトの件数をここに併記しない。このカードは先頭1銘柄しか出しておらず、
        # 件数と上限額を並べると「その件数すべてに この上限」と読めてしまう
        note = (
            f"{ticker} は{strategy_label}。1銘柄あたり取得金額 {fmt.money(limit)} まで。"
            "時価が上限を超えても超過扱いにはなりません。"
        )

    return CapacityView(
        available=usage.available,
        ratio_text=ratio_text,
        usage_text=usage_text,
        bar_color_token=usage.bar_color_token,
        bar_width_percent=(
            _bar_width(usage.ratio) if usage.available and usage.ratio is not None else "0%"
        ),
        remaining_text=remaining_text,
        warning=warning,
        note=note,
    )


def _capacity(snapshot: PortfolioSnapshot) -> CapacityView | None:
    satellites = sorted(
        (h for h in snapshot.holdings if h.classification is Classification.SATELLITE),
        key=lambda h: h.ticker,
    )
    if not satellites:
        return None
    holding = satellites[0]
    if holding.strategy is None:
        # Classification.SATELLITE は Holding.__post_init__ で戦略必須が保証されている
        # （python -O でも消えない検査。設計 3節・運用の指示で assert を禁止）
        raise ValueError(f"戦略運用の銘柄に戦略が無い: {holding.ticker}")
    # 上限は銘柄の戦略ごとに引く。カードの構造は変えない（設計書 2-3）
    limit = snapshot.settings.limit_for(holding.strategy)
    cost = satellite_cost_basis(holding)
    usage = satellite_usage(cost, limit)
    return _capacity_view(
        usage,
        cost,
        limit,
        holding.ticker,
        include_usage_text=True,
        include_note=True,
        strategy_label=STRATEGY_LABEL[holding.strategy],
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


def _holdings_count_view(count: int, limit: int | None) -> HoldingsCountView:
    usage = holdings_count_usage(count, limit)
    if usage.limit is None:
        return HoldingsCountView(count_text=f"{count} 銘柄（上限なし）", warning=None)
    if usage.level is CountLimitLevel.REACHED:
        warning = StatusBadge(Status.CAUTION, "上限に達しています")
    elif usage.level is CountLimitLevel.EXCEEDED:
        warning = StatusBadge(Status.WORSENED, "上限を超えています")
    else:
        # 仕様 節7: 上限が設定されているなら NORMAL でも「－」を出す
        # （バッジなしは「上限なし」だけ。色と記号の併記規則）
        warning = StatusBadge(Status.UNCHANGED, "上限の範囲内")
    return HoldingsCountView(count_text=f"{count} / 上限 {limit}", warning=warning)


# --- コア配当 ------------------------------------------------------------------


def _core_dividend(
    snapshot: PortfolioSnapshot, valuations: dict[str, HoldingValuation]
) -> CoreDividendView:
    cores = sorted(
        (h for h in snapshot.holdings if h.classification is Classification.CORE),
        key=lambda h: h.ticker,
    )
    tickers_text = " ／ ".join(h.ticker for h in cores)

    core_tickers = {h.ticker for h in cores}
    forecast_agg = aggregate([valuations[h.ticker].annual_dividend for h in cores])
    history = (
        build_dividend_history(snapshot.dividend_receipts, core_tickers, snapshot.today)
        if snapshot.dividend_receipts is not None and snapshot.today is not None and cores
        else None
    )

    next_text = None
    next_badge = None
    next_note = None

    # next_dividend_date で絞ったあとも、その属性の型は date | None のまま
    # （mypy は属性条件によるフィルタを追えない）。日付を組にして持ち、
    # 絞り込み後の非 None をここで明示する
    candidates = [
        (h.next_dividend_date, h) for h in cores if h.next_dividend_date is not None
    ]
    if candidates:
        next_date, chosen = min(candidates, key=lambda pair: pair[0])
        if chosen.next_dividend_per_share is not None:
            next_text = (
                f"{chosen.ticker} {fmt.ymd(next_date)} ／ "
                f"{fmt.money(chosen.next_dividend_per_share)} /株"
            )
        else:
            next_badge = StatusBadge(Status.MISSING, "次回配当予定：データ不足")
            next_note = (
                f"最終更新 {fmt.ymd(snapshot.data_as_of)} ／ "
                "1株当たり配当を取得できていません"
                if snapshot.data_as_of
                else "1株当たり配当を取得できていません"
            )
    else:
        next_badge = StatusBadge(Status.MISSING, "次回配当予定：データ不足")
        next_note = (
            f"最終更新 {fmt.ymd(snapshot.data_as_of)} ／ 1株当たり配当を取得できていません"
            if snapshot.data_as_of
            else "1株当たり配当を取得できていません"
        )

    return CoreDividendView(
        tickers_text=tickers_text,
        received=_received_this_year(snapshot, core_tickers),
        forecast=_amount_view(forecast_agg, signed=False),
        next_dividend_text=next_text,
        next_dividend_badge=next_badge,
        next_dividend_note=next_note,
        history=history,
    )


def _received_this_year(snapshot: PortfolioSnapshot, core_tickers: set[str]) -> AmountView:
    """今年の受取（実績）。SBI の配当 CSV の受取を、コアのティッカーで照合して円・税引後で合計する。

    設計 `docs/specs/2026-09-24-3d-charts-design.md` 4-1〜4-4: ドルへ換算しない／
    「今年」は JST の今日の暦年・受渡日で数える（未来日は数えない）／
    未取込（`dividend_receipts is None`）は欠損、取り込んだうえで該当なしは ¥0。
    """
    receipts = snapshot.dividend_receipts
    today = snapshot.today
    if receipts is None or today is None:
        missing = missing_amount_view()
        return AmountView(
            text=missing.text,
            color_token=missing.color_token,
            screen_reader_label=missing.screen_reader_label,
        )
    total = sum(
        (
            r.amount_jpy
            for r in receipts
            if r.ticker is not None
            and r.ticker in core_tickers
            and r.received_on.year == today.year
            and r.received_on <= today
        ),
        Decimal(0),
    )
    text = fmt.yen(total)
    return AmountView(text=text, color_token="text-primary", screen_reader_label=text)


# --- 保有銘柄カード -------------------------------------------------------------


def _gain_view(valuation: HoldingValuation) -> AmountView:
    if valuation.gain is None:
        missing = missing_amount_view()
        return AmountView(
            text=missing.text,
            color_token=missing.color_token,
            screen_reader_label=missing.screen_reader_label,
        )
    signed_view = signed_amount_view(valuation.gain, valuation.gain_ratio)
    return AmountView(
        text=signed_view.text,
        color_token=signed_view.color_token,
        screen_reader_label=signed_view.screen_reader_label,
    )


def _alert_count_text(holding: Holding) -> str:
    if holding.alerts is None:
        return "要確認 ? 件"
    return f"要確認 {len(holding.alerts)} 件"


def _yield_text(holding: Holding) -> str:
    if holding.dividend_yield is None:
        return missing_amount_view().text
    return fmt.percent(holding.dividend_yield)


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


def _holding_card(
    holding: Holding,
    valuation: HoldingValuation,
    overall: StatusBadge,
    capacity: CapacityView | None,
) -> HoldingCardView:
    classification_token = (
        "core" if holding.classification is Classification.CORE else "satellite"
    )
    market_value_text = (
        fmt.money(valuation.market_value)
        if valuation.market_value is not None
        else missing_amount_view().text
    )
    return HoldingCardView(
        ticker=holding.ticker,
        name=holding.name,
        classification_token=classification_token,
        category_label=holding.category_label,
        market_value_text=market_value_text,
        gain=_gain_view(valuation),
        overall=overall,
        alert_count_text=_alert_count_text(holding),
        yield_text=_yield_text(holding),
        last_analyzed_text=_last_analyzed_text(holding),
        thesis_text=_thesis_text(holding),
        summary=_summary(holding),
        capacity=capacity,
    )


def _holding_cards(
    snapshot: PortfolioSnapshot, valuations: dict[str, HoldingValuation]
) -> tuple[HoldingCardView, ...]:
    cards: list[HoldingCardView] = []
    for holding in snapshot.holdings:
        valuation = valuations[holding.ticker]
        usage = None
        capacity = None
        if holding.classification is Classification.SATELLITE:
            if holding.strategy is None:
                # Classification.SATELLITE は Holding.__post_init__ で戦略必須が保証されている
                # （python -O でも消えない検査。設計 3節・運用の指示で assert を禁止）
                raise ValueError(f"戦略運用の銘柄に戦略が無い: {holding.ticker}")
            limit = snapshot.settings.limit_for(holding.strategy)
            cost = satellite_cost_basis(holding)
            usage = satellite_usage(cost, limit)
            # コア銘柄には上限バーを出さない。サテライトのカードにだけ再掲する
            capacity = _capacity_view(
                usage,
                cost,
                limit,
                holding.ticker,
                include_usage_text=False,
                include_note=False,
            )
        overall = overall_status(holding, valuation, usage)
        cards.append(_holding_card(holding, valuation, overall, capacity))
    return tuple(cards)


# 組の定義。ラベルと注記は表示専用で、判定には使わない
_GROUPS: tuple[tuple[Classification, str, str], ...] = (
    (Classification.CORE, CLASSIFICATION_LABEL[Classification.CORE], "長期保有・上限なし"),
    (
        Classification.SATELLITE,
        CLASSIFICATION_LABEL[Classification.SATELLITE],
        "1銘柄あたり上限あり",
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
        "実績：SBI証券の登録データ　予想：直近の1株当たり配当 × 現在保有数量",
    ]
    if snapshot.is_sample:
        lines.append("すべて架空のサンプルデータです。注文機能はありません。")
    return SourceFooterView(lines=tuple(lines))
