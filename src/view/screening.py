"""候補の画面（`/screening`）の表示用データを組み立てる（作り直し② C 部 Task 8）。

値を集めるのは `src/market/candidate_list.py`。数値を文字列にするのはここだけで、テンプレートは描くだけにする。
"""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from urllib.parse import urlencode

from src.analysis.judgement import Verdict
from src.analysis.segments import Segment
from src.domain.labels import (
    CONDITION_LABEL,
    CONDITION_RULE,
    SEGMENT_CAUTION,
    SEGMENT_CONDITIONS,
    SEGMENT_LABEL,
    streak_text,
)
from src.domain.screening import Market
from src.market.candidate_list import (
    CandidateItem,
    CandidateList,
    ComparisonState,
    Earnings,
    EarningsReason,
    EarningsSource,
    HeldValue,
)
from src.view import format as fmt
from src.view.nav import build_nav
from src.view.sections import LinkChipView, NavItem

PATH = "/screening"

MARKET_ORDER: tuple[Market, ...] = (Market.US, Market.JP)
_MARKET_LABEL: dict[Market, str] = {Market.US: "米国株", Market.JP: "日本株"}

JP_NOTICE_TEXT = "日本株の評価ルールは設計中です。米国株とは別ルールで作ります。"
UNAVAILABLE_TEXT = "候補のデータを読めません（更新を待っています）"

_REBOUND_NOTE = "! 相場が大きく下げた後の戻りの途中です。強さの信号が外れやすい時期です"

_ORDER_TEXT: dict[Segment, str] = {
    Segment.CORE: "持っていない業種を先に、増配の長い順",
    Segment.ROTATION: "指数より強かった順",
    Segment.MULTIBAGGER: "現金に比べて安い順",
}

_NOT_A_SIGNAL = "乗り換えの合図ではありません"
_NOT_ALIGNED_TEXT = "候補と今の銘柄で、株価の日か版が違うため、比べは出していません"
_NO_HOLDING_TEXT = "乗換戦略の銘柄は持っていません"
_ETF_TEXT = "市場全体の ETF です。個別企業の条件は当てません"
_UNLINKED_TEXT = "銘柄の対応を確かめられません"
_NEW_INDUSTRY_TEXT = "持っていない業種"
_DIVIDEND_NOTE = "配当を払っていない会社を含みます"

# 理由の内訳を出す数
_MAX_REASONS = 5

_STATE_TEXT: dict[str, str] = {
    Verdict.MET.value: "▲ そろった",
    Verdict.UNMET.value: "▼ そろわない",
    Verdict.UNKNOWN.value: "? 判定できない",
}
_OVEREXTENDED_TEXT = "! 上がりすぎ"


@dataclass(frozen=True)
class CheckLineView:
    name: str
    state_text: str


@dataclass(frozen=True)
class CandidateRowView:
    symbol: str
    name: str | None
    href: str | None  # 銘柄の対応を確かめられないときは None
    value_text: str | None = None
    new_industry_text: str | None = None
    note_text: str | None = None
    checks: tuple[CheckLineView, ...] = ()
    earnings_text: str | None = None
    reason_text: str | None = None
    passed_text: str | None = None
    pass_action: str | None = None  # 見送れる行だけ（ETF・対応を確かめられない行は None）


@dataclass(frozen=True)
class StockUnknownView:
    symbol: str
    href: str | None
    conditions_text: str
    note_text: str | None = None  # 銘柄の対応を確かめられない行だけ


@dataclass(frozen=True)
class UnknownView:
    """判定できない銘柄と会社の数。銘柄の行と、足りない値ごとの会社の数を持つ。"""

    heading: str
    stock_text: str | None  # 一式を読めていないときは None
    stocks: tuple[StockUnknownView, ...]
    company_text: str
    reasons: tuple[str, ...]
    note_text: str | None


@dataclass(frozen=True)
class RuleLineView:
    name: str
    text: str


@dataclass(frozen=True)
class ScreeningView:
    nav: tuple[NavItem, ...]
    tabs: tuple[LinkChipView, ...]
    is_sample: bool = False
    segments: tuple[LinkChipView, ...] = ()
    jp_notice_text: str | None = None
    summary_text: str | None = None
    limit_text: str | None = None
    notes: tuple[str, ...] = ()
    held_lines: tuple[str, ...] = ()
    segment_value: str = ""  # 見送るフォームで送る枠
    order_text: str | None = None
    rows: tuple[CandidateRowView, ...] = ()
    overextended_heading: str | None = None
    overextended: tuple[CandidateRowView, ...] = ()
    unknown: UnknownView | None = None
    rules: tuple[RuleLineView, ...] = ()


def _href(params: Mapping[str, str], key: str, value: str) -> str:
    return f"{PATH}?{urlencode({**params, key: value})}"


def _tabs(params: Mapping[str, str], market: Market) -> tuple[LinkChipView, ...]:
    return tuple(
        LinkChipView(_MARKET_LABEL[option], _href(params, "market", option.value), option is market)
        for option in MARKET_ORDER
    )


def _segments(params: Mapping[str, str], segment: Segment) -> tuple[LinkChipView, ...]:
    return tuple(
        LinkChipView(label, _href(params, "segment", option.value), option is segment)
        for option, label in SEGMENT_LABEL.items()
    )


def _summary(found: CandidateList) -> str:
    if not found.available:
        return UNAVAILABLE_TEXT
    # 長期保有は株価を使わないので、引けの日が無い
    on = "" if found.trade_date is None else f"（{fmt.slash_day(found.trade_date)} の引け）"
    if found.qualified_total == 0:
        return f"条件がそろった候補はありません{on}"
    return f"条件がそろった候補は {found.qualified_total} 銘柄{on}"


def signed_whole_percent(value: int) -> str:
    """指数に対する上昇率（1% 刻みの整数）。"""
    if value == 0:
        return "0%"
    sign = fmt.MINUS if value < 0 else "+"
    return f"{sign}{abs(value)}%"


def _value_text(segment: Segment, item: CandidateItem) -> str | None:
    if item.rank is None:
        return None
    if segment is Segment.ROTATION:
        return f"指数に対する上昇率 {signed_whole_percent(item.rank)}"
    if segment is Segment.MULTIBAGGER:
        return f"FCF 利回り {fmt.percent(Decimal(item.rank) / 10)}"
    if item.coverage is None:
        return f"増配 {streak_text(item.rank)}"
    return f"増配 {streak_text(item.rank)}・FCF は配当の {Decimal(item.coverage) / 10:.1f} 倍"


def _held_lines(found: CandidateList) -> tuple[str, ...]:
    if found.comparison is None:
        return ()
    if found.comparison is ComparisonState.NO_HOLDING:
        return (_NO_HOLDING_TEXT,)
    if found.comparison is ComparisonState.NOT_ALIGNED:
        return (_NOT_ALIGNED_TEXT,)

    def line(value: HeldValue) -> str:
        shown = "出せません" if value.rank is None else signed_whole_percent(value.rank)
        return f"今の {value.symbol}：指数に対する上昇率 {shown}"

    return (*(line(value) for value in found.held), _NOT_A_SIGNAL)


def earnings_day_text(value: Earnings) -> str:
    if value.day is None:
        return "次の決算の日は分かりません"
    day = f"{value.day.year}/{value.day.month}/{value.day.day}"
    if value.source is EarningsSource.ENTERED:
        return f"次の決算 {day}（入力した日）"
    return f"次の決算 {day} ごろ（推定）"


def earnings_reason_text(value: Earnings, risk_days: int) -> str | None:
    if value.reason is EarningsReason.SOON:
        return f"! 決算まで {risk_days} 営業日以内です。買う前に確かめ直す"
    if value.reason is EarningsReason.OVERDUE:
        return "! 推定の日を過ぎています。発表済みか確かめる"
    if value.reason is EarningsReason.UNKNOWN:
        return "? 決算の日を確かめる"
    return None


def check_state_text(key: str, state: str) -> str:
    """条件の状態の文（記号つき）。"""
    if key == "not_overextended" and state == Verdict.UNMET.value:
        return _OVEREXTENDED_TEXT
    return _STATE_TEXT[state]


def _checks(item: CandidateItem) -> tuple[CheckLineView, ...]:
    lines = []
    for key, name in CONDITION_LABEL.items():
        state = item.checks.get(key)
        if state is None:
            continue
        lines.append(CheckLineView(name, check_state_text(key, state)))
    return tuple(lines)


def _link(item: CandidateItem) -> str | None:
    return f"/holdings/{item.symbol}" if item.linked else None


def _row(
    segment: Segment, item: CandidateItem, risk_days: int, *, can_pass: bool
) -> CandidateRowView:
    passed = None if item.passed_on is None else f"{fmt.slash_day(item.passed_on)} に見送り"
    earnings = item.earnings
    return CandidateRowView(
        symbol=item.symbol,
        name=item.name if item.linked else None,
        href=_link(item),
        value_text=None if item.is_etf else _value_text(segment, item),
        new_industry_text=_NEW_INDUSTRY_TEXT if item.new_industry else None,
        note_text=_ETF_TEXT if item.is_etf else (None if item.linked else _UNLINKED_TEXT),
        checks=_checks(item),
        earnings_text=None if earnings is None else earnings_day_text(earnings),
        reason_text=None if earnings is None else earnings_reason_text(earnings, risk_days),
        passed_text=passed,
        pass_action=(
            f"/candidates/{item.symbol}/pass" if can_pass and item.linked and not item.is_etf else None
        ),
    )


def _unknown(found: CandidateList) -> UnknownView:
    stocks = tuple(
        StockUnknownView(
            symbol=item.symbol,
            href=_link(item),
            conditions_text="・".join(
                name
                for key, name in CONDITION_LABEL.items()
                if item.checks.get(key) == Verdict.UNKNOWN.value
            ),
            note_text=None if item.linked else _UNLINKED_TEXT,
        )
        for item in found.unknown
    )
    # 長期保有は株価を使わないので、株価を取った後の銘柄の数は出さない
    has_prices = found.available and found.segment is not Segment.CORE
    return UnknownView(
        heading=f"判定できない {len(found.unknown) + found.unknown_companies:,}",
        stock_text=(
            f"株価を取った後に判定できなくなった銘柄 {len(found.unknown):,}" if has_prices else None
        ),
        stocks=stocks,
        company_text=f"財務の値が足りず判定できない会社 {found.unknown_companies:,} 社",
        reasons=tuple(f"{name} {count:,} 社" for name, count in found.unknown_reasons[:_MAX_REASONS]),
        note_text=_DIVIDEND_NOTE if found.segment is Segment.CORE else None,
    )


def build_screening(
    found: CandidateList, *, risk_days: int, is_sample: bool = False, scenario: str | None = None
) -> ScreeningView:
    """米国株の画面。`scenario` はダミー表示のときだけ渡す（チップのリンクに引き継ぐ）。"""
    segment = found.segment
    params = {"market": Market.US.value, "segment": segment.value}
    if scenario is not None:
        params["scenario"] = scenario
    listed = sum(1 for item in found.qualified if not item.is_etf)
    notes = [SEGMENT_CAUTION[segment]]
    if found.rebound is not None and found.rebound.verdict is Verdict.MET:
        notes.append(_REBOUND_NOTE)
    return ScreeningView(
        nav=build_nav(PATH),
        tabs=_tabs(params, Market.US),
        is_sample=is_sample,
        segments=_segments(params, segment),
        summary_text=_summary(found),
        limit_text=f"上から {listed} 銘柄を出しています" if found.qualified_total > listed else None,
        notes=tuple(notes),
        held_lines=_held_lines(found),
        order_text=_ORDER_TEXT[segment] if found.qualified else None,
        segment_value=segment.value,
        rows=tuple(
            _row(segment, item, risk_days, can_pass=not is_sample) for item in found.qualified
        ),
        overextended_heading=(
            f"上がりすぎの銘柄 {len(found.overextended)}" if found.overextended else None
        ),
        overextended=tuple(
            _row(segment, item, risk_days, can_pass=not is_sample) for item in found.overextended
        ),
        unknown=_unknown(found),
        rules=tuple(
            RuleLineView(CONDITION_LABEL[key], CONDITION_RULE[key]) for key in SEGMENT_CONDITIONS[segment]
        ),
    )


def build_japan(segment: Segment) -> ScreeningView:
    """日本株は案内だけ（データを読まない）。"""
    params = {"market": Market.JP.value, "segment": segment.value}
    return ScreeningView(nav=build_nav(PATH), tabs=_tabs(params, Market.JP), jp_notice_text=JP_NOTICE_TEXT)
