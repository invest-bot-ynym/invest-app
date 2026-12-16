"""保有・候補画面の表示用データを組み立てる。仕様 4-3・5章・7-2。

数値を文字列にするのはここ（と format.py）だけ。テンプレートは描くだけにする。
"""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from urllib.parse import urlencode

from src.domain.candidate import buy_price_gap
from src.domain.labels import chip_label
from src.domain.list_state import (
    ListState,
    SectionFill,
    candidates_fill,
    holdings_fill,
    resolve_list_state,
)
from src.domain.overall_status import overall_status
from src.domain.satellite import UNAVAILABLE_USAGE, satellite_usage
from src.domain.screen_state import satellite_cost_basis
from src.domain.sorting import (
    CANDIDATE_SORT_LABEL,
    HOLDING_SORT_LABEL,
    CandidateSort,
    HoldingSort,
    parse_candidate_sort,
    parse_holding_sort,
    sort_candidates,
    sort_holdings,
)
from src.domain.types import (
    Candidate,
    Classification,
    Holding,
    PortfolioSnapshot,
    Settings,
)
from src.domain.valuation import value_holding
from src.view import format as fmt
from src.view.badge import Status, StatusBadge, missing_amount_view, signed_amount_view
from src.view.common import ListCommon
from src.view.nav import build_nav
from src.view.sections import (
    CandidateRowView,
    CandidatesSectionView,
    EmptyCardView,
    ErrorCardView,
    HoldingRowView,
    HoldingsSectionView,
    NavItem,
    RowValueView,
    SectionEmptyView,
    SectionUnreadableView,
    SortChipView,
)

PATH = "/holdings"

_CLASSIFICATION_TOKEN: dict[Classification, str] = {
    Classification.CORE: "core",
    Classification.SATELLITE: "satellite",
}

# 登録も候補追加も Phase 1 では作らない。それでも遷移先は用意する
# （押しても何も起きないボタンにしないため）
_ACTION_HREF = "/settings"


@dataclass(frozen=True)
class HoldingsView:
    state: ListState
    nav: tuple[NavItem, ...]
    updated_at_text: str | None
    is_sample: bool
    # テンプレートに基本状態の分岐をさせない（仕様 7-3）。骨組みを描くか
    # どうかもここで決めて渡す
    show_skeleton: bool = False
    holdings: HoldingsSectionView | None = None
    candidates: CandidatesSectionView | None = None
    error: ErrorCardView | None = None
    empty: EmptyCardView | None = None


# --- 値の組み立て ---------------------------------------------------------------


def _missing_value() -> RowValueView:
    """欠損。emphasized を引数に取らないのは、無い値を強調しないため。

    強調は「この軸で並んでいる」ことの説明なので、末尾に落ちた欠損に
    付けても何も説明しない（仕様 5-4）。
    """
    view = missing_amount_view()
    return RowValueView(
        text=view.text,
        color_token=view.color_token,
        screen_reader_label=view.screen_reader_label,
        emphasized=False,
    )


def _plain_value(text: str, reading: str, *, emphasized: bool) -> RowValueView:
    return RowValueView(
        text=text,
        color_token="text-primary",
        screen_reader_label=reading,
        emphasized=emphasized,
    )


def _money_value(value: Decimal | None, *, emphasized: bool) -> RowValueView:
    if value is None:
        return _missing_value()
    return _plain_value(fmt.money(value), fmt.money_reading(value), emphasized=emphasized)


def _percent_value(value: Decimal | None, *, emphasized: bool) -> RowValueView:
    if value is None:
        return _missing_value()
    return _plain_value(
        fmt.percent(value), fmt.percent_reading(value), emphasized=emphasized
    )


def _gain_value(
    gain: Decimal | None, ratio: Decimal | None, *, emphasized: bool
) -> RowValueView:
    if gain is None:
        return _missing_value()
    view = signed_amount_view(gain, ratio)
    return RowValueView(
        text=view.text,
        color_token=view.color_token,
        screen_reader_label=view.screen_reader_label,
        emphasized=emphasized,
    )


def _not_applicable() -> RowValueView:
    """コアの上限使用率。「取れなかった」ではなく「そもそも無い」。"""
    badge = StatusBadge(status=Status.UNCHANGED, label="対象外")
    return RowValueView(
        text=badge.text,
        color_token=badge.color_token,
        screen_reader_label=badge.screen_reader_label,
        emphasized=False,
    )


# --- URL ----------------------------------------------------------------------


def _normalized(query: Mapping[str, str]) -> dict[str, str]:
    """引き継ぐパラメータを、正規化した値で組み直す。

    知らないパラメータは落とす。素通しするとURLに任意の値を紛れ込ませる
    経路になる。既定も明示的に載せる（リンク先を見れば並び順が分かるように）。
    """
    params = {
        "holdings_sort": parse_holding_sort(query.get("holdings_sort")).value,
        "candidates_sort": parse_candidate_sort(query.get("candidates_sort")).value,
    }
    scenario = query.get("scenario")
    if scenario:
        params["scenario"] = scenario
    return params


def _chip_href(params: Mapping[str, str], key: str, value: str) -> str:
    return f"{PATH}?{urlencode({**params, key: value})}"


def _holding_chips(params: Mapping[str, str], current: HoldingSort) -> tuple[SortChipView, ...]:
    return tuple(
        SortChipView(
            label=HOLDING_SORT_LABEL[option],
            href=_chip_href(params, "holdings_sort", option.value),
            is_current=option is current,
        )
        for option in HoldingSort
    )


def _candidate_chips(
    params: Mapping[str, str], current: CandidateSort
) -> tuple[SortChipView, ...]:
    return tuple(
        SortChipView(
            label=CANDIDATE_SORT_LABEL[option],
            href=_chip_href(params, "candidates_sort", option.value),
            is_current=option is current,
        )
        for option in CandidateSort
    )


# --- 行 ------------------------------------------------------------------------


def _holding_row(
    holding: Holding, key: HoldingSort, settings: Settings
) -> HoldingRowView:
    valuation = value_holding(holding)
    # コア銘柄には上限も戦略も無い。便宜上の上限を渡すのではなく、
    # 「値なし」をそのまま使う（どの上限を渡しても結果は同じだが、
    # 乗換の上限を渡すと「コアに乗換の上限を当てている」と読めてしまう）
    if holding.strategy is None:
        usage = UNAVAILABLE_USAGE
    else:
        usage = satellite_usage(
            satellite_cost_basis(holding), settings.limit_for(holding.strategy)
        )

    if key is HoldingSort.USAGE:
        trailing_label = "上限"
        if holding.classification is Classification.CORE:
            trailing = _not_applicable()
        else:
            trailing = _percent_value(usage.ratio, emphasized=usage.ratio is not None)
    else:
        trailing_label = "利回り"
        trailing = _percent_value(
            holding.dividend_yield,
            emphasized=key is HoldingSort.YIELD and holding.dividend_yield is not None,
        )

    return HoldingRowView(
        ticker=holding.ticker,
        name=holding.name,
        href=f"{PATH}/{holding.ticker}",
        classification_token=_CLASSIFICATION_TOKEN[holding.classification],
        category_label=chip_label(holding.classification, holding.strategy),
        market_value=_money_value(
            valuation.market_value,
            emphasized=key is HoldingSort.VALUE and valuation.market_value is not None,
        ),
        gain=_gain_value(
            valuation.gain,
            valuation.gain_ratio,
            emphasized=key is HoldingSort.GAIN_RATIO and valuation.gain is not None,
        ),
        overall=overall_status(holding, valuation, usage),
        trailing_label=trailing_label,
        trailing=trailing,
    )


def _gap_value(candidate: Candidate, *, emphasized: bool) -> RowValueView:
    """想定買値との差。到達済みを負の率で表さない（仕様 5-3）。

    StatusBadge を経由するのは、色と読み上げ名を Status から一意に決めるため。
    text にはラベルだけを入れる（記号は行の中で別に描かない）。
    """
    gap = buy_price_gap(candidate.price, candidate.target_buy_price)
    # ratio の None も見る。「available なら ratio がある」は型で表せない
    if not gap.available or gap.ratio is None:
        return _missing_value()

    if gap.reached:
        badge = StatusBadge(status=Status.IMPROVED, label="もう買える")
    else:
        badge = StatusBadge(
            status=Status.UNCHANGED, label=f"あと {fmt.signed_percent(gap.ratio)}"
        )

    return RowValueView(
        text=badge.label,
        color_token=badge.color_token,
        screen_reader_label=badge.screen_reader_label,
        emphasized=emphasized,
    )


def _analysis_badge(candidate: Candidate) -> StatusBadge:
    if candidate.analysis is None:
        return StatusBadge(status=Status.MISSING, label="未分析")
    if candidate.analysis.last_analyzed is None:
        return StatusBadge(status=Status.MISSING, label="分析日不明")
    return StatusBadge(
        status=Status.UNCHANGED,
        label=f"{fmt.ymd(candidate.analysis.last_analyzed)} 分析",
    )


def _candidate_row(candidate: Candidate, key: CandidateSort) -> CandidateRowView:
    gap = buy_price_gap(candidate.price, candidate.target_buy_price)
    return CandidateRowView(
        ticker=candidate.ticker,
        name=candidate.name,
        href=f"{PATH}/{candidate.ticker}",
        classification_token=_CLASSIFICATION_TOKEN[candidate.planned_classification],
        # まだ買っていない。確定した区分と見分ける
        category_label=f"{candidate.category_label}（想定）",
        price=_money_value(candidate.price, emphasized=False),
        gap=_gap_value(
            candidate, emphasized=key is CandidateSort.GAP and gap.available
        ),
        analysis=_analysis_badge(candidate),
        dividend_yield=_percent_value(
            candidate.dividend_yield,
            emphasized=key is CandidateSort.YIELD
            and candidate.dividend_yield is not None,
        ),
    )


# --- 節と画面 ------------------------------------------------------------------


def _holdings_section(
    snapshot: PortfolioSnapshot, params: Mapping[str, str], key: HoldingSort
) -> HoldingsSectionView:
    fill = holdings_fill(snapshot)
    if fill is SectionFill.EMPTY:
        return HoldingsSectionView(
            count_text="0銘柄",
            empty=SectionEmptyView(
                message="まだ保有銘柄がありません",
                action_label="銘柄を登録する",
                action_href=_ACTION_HREF,
            ),
        )

    settings = snapshot.settings
    rows = tuple(
        _holding_row(holding, key, settings)
        for holding in sort_holdings(snapshot.holdings, key, settings)
    )
    return HoldingsSectionView(
        count_text=f"{len(rows)}銘柄",
        chips=_holding_chips(params, key),
        rows=rows,
    )


def _candidates_section(
    snapshot: PortfolioSnapshot, params: Mapping[str, str], key: CandidateSort
) -> CandidatesSectionView:
    fill = candidates_fill(snapshot)

    if fill is SectionFill.UNREADABLE:
        # 「0銘柄」と書くと「要調査銘柄がありません」と同じ意味に見える
        return CandidatesSectionView(
            count_text="件数不明",
            unreadable=SectionUnreadableView(
                badge=StatusBadge(status=Status.MISSING, label="読み込めませんでした"),
                message=(
                    "要調査銘柄を読み込めませんでした。"
                    "時間をおいて再読み込みしてください。"
                ),
            ),
        )

    if fill is SectionFill.EMPTY:
        return CandidatesSectionView(
            count_text="0銘柄",
            empty=SectionEmptyView(
                message="要調査銘柄がありません",
                action_label="要調査銘柄を追加する",
                action_href=_ACTION_HREF,
            ),
        )

    rows = tuple(
        _candidate_row(candidate, key)
        for candidate in sort_candidates(snapshot.candidates, key)
    )
    return CandidatesSectionView(
        count_text=f"{len(rows)}銘柄",
        chips=_candidate_chips(params, key),
        rows=rows,
    )


def build_holdings(
    snapshot: PortfolioSnapshot,
    query: Mapping[str, str] | None = None,
    current_path: str = PATH,
) -> HoldingsView:
    """クエリ全体を受け取る。チップのリンクが全パラメータを写すため（仕様 7-2）。"""
    query = query or {}
    params = _normalized(query)
    holdings_key = parse_holding_sort(query.get("holdings_sort"))
    candidates_key = parse_candidate_sort(query.get("candidates_sort"))

    state = resolve_list_state(snapshot)
    # loading では最終更新日時も出さない。「いつ時点か」をまだ言い切れない
    show_updated_at = state is not ListState.LOADING
    common: ListCommon = {
        "state": state,
        "nav": build_nav(current_path),
        "updated_at_text": (
            fmt.ymd_hm(snapshot.updated_at)
            if show_updated_at and snapshot.updated_at
            else None
        ),
        "is_sample": snapshot.is_sample,
    }

    if state is ListState.LOADING:
        return HoldingsView(**common, show_skeleton=True)

    if state is ListState.ERROR:
        return HoldingsView(
            **common,
            error=ErrorCardView(
                message="データを取得できませんでした。",
                items=snapshot.error_unavailable_items,
                no_previous_note=None,
            ),
        )

    if state is ListState.EMPTY:
        return HoldingsView(
            **common,
            empty=EmptyCardView(
                message="保有銘柄も要調査銘柄も登録されていません。",
                action_label="銘柄を登録する",
            ),
        )

    return HoldingsView(
        **common,
        holdings=_holdings_section(snapshot, params, holdings_key),
        candidates=_candidates_section(snapshot, params, candidates_key),
    )
