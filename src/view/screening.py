"""候補の画面（`/screening`）の表示用データを組み立てる（作り直し② C 部 Task 8）。

値を集めるのは `src/market/candidate_list.py`。数値を文字列にするのはここだけで、テンプレートは描くだけにする。
形は `docs/design/2026-12-25-p4-parts.md` の 3-3。
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from fractions import Fraction
from urllib.parse import urlencode

from src.analysis.candidates import PricePosition
from src.analysis.followup import Summary
from src.analysis.judgement import Verdict
from src.analysis.segments import Segment
from src.domain.gauge import Cell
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
)
from src.market.us_market_time import to_new_york
from src.view import format as fmt
from src.view.followup import followup_line
from src.view.hero import HeroLine, HeroView, count_gauge
from src.view.nav import FrameView, Tab
from src.view.scale import PairRowView, bars, signed_whole_percent
from src.view.sections import LinkChipView, LinkView

PATH = "/screening"

_MARKET_LABEL: dict[Market, str] = {Market.US: "米国株", Market.JP: "日本株"}

JP_NOTICE_TEXT = "日本株の評価ルールは設計中です。米国株とは別ルールで作ります。"
UNAVAILABLE_TEXT = "候補のデータを読めません"
_UNAVAILABLE_NEXT = "更新を待っています"
_NONE_QUALIFIED = "条件がそろった候補はありません"
_WORD = "条件がそろった候補"

_REBOUND_NOTE = "! 相場が大きく下げた後の戻りの途中です。強さの信号が外れやすい時期です"

_ORDER_TEXT: dict[Segment, str] = {
    Segment.CORE: "連続増配の長い順",
    Segment.ROTATION: "対 S&P 500 の強い順",
    Segment.MULTIBAGGER: "FCF 利回りの高い順",
}
# 並び順の断り。上から順に良い銘柄だと読めてしまう枠にだけ出す（試しの結果は設計 26 章）
_ORDER_NOTE: dict[Segment, str] = {
    Segment.ROTATION: "良い順ではありません。上の銘柄ほど大きく上がった後で、買ってすぐ損切りになりやすい傾向があります",
}
# 行の右端の値が何か。節の題の右と上がりすぎの行の頭に 1 回だけ見せ、行では読み上げにだけ使う
_VALUE_NAME: dict[Segment, str] = {
    Segment.CORE: "連続増配",
    Segment.ROTATION: "対 S&P 500",
    Segment.MULTIBAGGER: "FCF 利回り",
}

# 画面に出す条件の名前（助詞を入れない短い名詞）。AI に渡す文は `CONDITION_LABEL` のまま
SHORT_CONDITION_LABEL: dict[str, str] = {
    "quality": "業績品質",
    "growth": "業績成長",
    "strength": "強さ",
    "not_overextended": "過熱なし",
    "price": "株価",
    "fcf": "手元現金",
    "shares": "株式数",
    "gap": "資産増加",
    "revenue": "売上成長",
    "streak": "増配",
    "no_loss": "黒字",
    "covered": "配当余力",
}

_NOT_A_SIGNAL = "乗り換えの合図ではありません"
_NOT_ALIGNED_TEXT = "候補と今の銘柄で、株価の日か版が違うため、比較は出していません"
_NO_HOLDING_TEXT = "rotation の銘柄は持っていません"
_ETF_TEXT = "市場全体の ETF です。個別企業の条件は当てません"
_UNLINKED_TEXT = "銘柄の対応を確かめられません"
_NEW_INDUSTRY_TEXT = "持っていない業種"
_DIVIDEND_NOTE = "配当を払っていない会社を含みます"
_NO_VALUE = "データ不足"

# 理由の内訳を出す数
_MAX_REASONS = 5

_STATE_TEXT: dict[str, str] = {
    Verdict.MET.value: "▲ そろった",
    Verdict.UNMET.value: "▼ そろわない",
    Verdict.UNKNOWN.value: "? 判定できない",
}
_OVEREXTENDED_TEXT = "! 上がりすぎ"
NEAR_LIMIT_TEXT = "上がりすぎに近い"
_ISSUE_MARK = {Verdict.UNMET.value: "×", Verdict.UNKNOWN.value: "?"}


@dataclass(frozen=True)
class CandidateRowView:
    symbol: str
    name: str | None
    href: str | None  # 銘柄の対応を確かめられないときは None
    value_name: str | None = None
    value_text: str | None = None
    coverage_text: str | None = None
    position_text: str | None = None  # 1 年の安値と高値からの位置
    new_industry_text: str | None = None
    note_text: str | None = None
    issues: tuple[str, ...] = ()  # そろわない・判定できない条件
    earnings_text: str | None = None
    reason_text: str | None = None
    passed_text: str | None = None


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
    stock_text: str | None  # core は株価を使わないので None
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
    frame: FrameView
    other_market: LinkView
    other_market_note: str
    hero: HeroView | None = None  # 日本株の画面には無い
    is_sample: bool = False
    segments: tuple[LinkChipView, ...] = ()
    jp_notice_text: str | None = None
    caution_text: str | None = None
    followup_text: str | None = None  # 答え合わせの板の 2 行目。core とダミー表示では出さない
    rebound_text: str | None = None
    limit_text: str | None = None
    order_text: str | None = None
    order_note: str | None = None
    rows: tuple[CandidateRowView, ...] = ()
    copy_text: str = ""  # 「ティッカーをコピーする」で写る文。1 行に 1 つ。無い・上位 10 と同じなら空
    copy_line: str = ""  # その板の 2 行目
    top_text: str = ""  # 「上位 10 銘柄をコピーする」で写る文。写せる会社が 10 に足りなければ空
    top_line: str = ""
    held_bars: tuple[PairRowView, ...] = ()
    held_note: str | None = None
    value_name: str | None = None  # 行の右端の値の名前
    unknown: UnknownView | None = None  # 候補のデータを読めないときは None
    rules: tuple[RuleLineView, ...] = ()


def today_new_york() -> date:
    return to_new_york(datetime.now(UTC).replace(tzinfo=None)).date()


def _href(params: Mapping[str, str], key: str, value: str) -> str:
    return f"{PATH}?{urlencode({**params, key: value})}"


def _other_market(params: Mapping[str, str], market: Market) -> LinkView:
    return LinkView(_MARKET_LABEL[market], _href(params, "market", market.value))


def _segments(params: Mapping[str, str], segment: Segment) -> tuple[LinkChipView, ...]:
    return tuple(
        LinkChipView(label, _href(params, "segment", option.value), option is segment)
        for option, label in SEGMENT_LABEL.items()
    )


def _hero(found: CandidateList) -> HeroView:
    title = f"{SEGMENT_LABEL[found.segment]} の候補"
    if not found.available:
        return HeroView(
            view="close",
            title=f"{title}　判定できない",
            gauges=(count_gauge((Cell.WAIT,) * 3),),
            symbol="?",
            word="判定できない",
            sentence=UNAVAILABLE_TEXT,
            lines=(HeroLine(_UNAVAILABLE_NEXT),),
            is_part=True,
        )
    total = found.qualified_total
    if total == 0:
        return HeroView(
            view="close",
            title=f"{title}　なし",
            gauges=(count_gauge((Cell.OFF,)),),
            symbol="",
            word="候補",
            sentence=_NONE_QUALIFIED,
            is_part=True,
        )
    names = [item.symbol for item in found.qualified if not item.is_etf]
    return HeroView(
        view="close",
        title=f"{title}　{total} 銘柄",
        gauges=(count_gauge((Cell.CLEAR,) * min(total, 10), names=names),),
        symbol="",
        word=_WORD,
        number=f"{total:,}",
        number_label="銘柄",
        is_part=True,
    )


def _value_text(segment: Segment, item: CandidateItem) -> str | None:
    if item.rank is None:
        return None
    if segment is Segment.ROTATION:
        return signed_whole_percent(item.rank)
    if segment is Segment.MULTIBAGGER:
        return fmt.percent(Decimal(item.rank) / 10)
    return streak_text(item.rank)


def _coverage_text(segment: Segment, item: CandidateItem) -> str | None:
    if segment is not Segment.CORE or item.coverage is None:
        return None
    return f"現金／配当 {Decimal(item.coverage) / 10:.1f} 倍"


def _held(found: CandidateList) -> tuple[tuple[PairRowView, ...], str | None]:
    """（今の銘柄と、候補の 1 番目の棒, 一緒に出す 1 文）。rotation だけ。"""
    if found.comparison is None:
        return (), None
    if found.comparison is ComparisonState.NO_HOLDING:
        return (), _NO_HOLDING_TEXT
    if found.comparison is ComparisonState.NOT_ALIGNED:
        return (), _NOT_ALIGNED_TEXT
    first = next((item for item in found.qualified if not item.is_etf), None)
    values = [(value.symbol, value.rank, True) for value in found.held]
    if first is not None:
        values.append((first.symbol, first.rank, False))
    rows = bars(
        [
            (
                symbol,
                None if rank is None else Fraction(rank),
                _NO_VALUE if rank is None else signed_whole_percent(rank),
                is_now,
            )
            for symbol, rank, is_now in values
        ]
    )
    return rows, _NOT_A_SIGNAL


def earnings_day_text(value: Earnings, *, today: date) -> str:
    if value.day is None:
        return "次の決算の日は分かりません"
    day = fmt.day_label(value.day, today=today)
    if value.source is EarningsSource.ENTERED:
        return f"次の決算 {day}・入力した日"
    return f"次の決算 {day}ごろ"


def earnings_reason_text(value: Earnings, risk_days: int) -> str | None:
    if value.reason is EarningsReason.SOON:
        return f"! 決算まで {risk_days} 営業日以内です。買う前に確かめ直す"
    if value.reason is EarningsReason.OVERDUE:
        return "! 推定の日を過ぎています。発表済みか確かめる"
    if value.reason is EarningsReason.UNKNOWN:
        return "? 決算の日を確かめる"
    return None


def check_state_text(key: str, state: str) -> str:
    """条件の状態の文（記号つき）。AI に渡す事実が使う。"""
    if key == "not_overextended" and state == Verdict.UNMET.value:
        return _OVEREXTENDED_TEXT
    return _STATE_TEXT[state]


def _position_text(position: PricePosition) -> str | None:
    if position.from_low is None or position.from_high is None:
        return None
    low, high = signed_whole_percent(position.from_low), signed_whole_percent(position.from_high)
    return f"安値比 {low}・高値比 {high}（直近 1 年）"


def _issues(segment: Segment, item: CandidateItem) -> tuple[str, ...]:
    """そろわない条件と判定できない条件、上がりすぎの線に近い印。そろった条件は、どの行も同じになるので出さない。"""
    issues = []
    # 外す線があるのは rotation だけ
    if segment is Segment.ROTATION and item.position.is_near_limit:
        issues.append(f"! {NEAR_LIMIT_TEXT}")
    for key in CONDITION_LABEL:
        state = item.checks.get(key)
        if state is None or state == Verdict.MET.value:
            continue
        if key == "not_overextended" and state == Verdict.UNMET.value:
            issues.append(_OVEREXTENDED_TEXT)
        else:
            issues.append(f"{_ISSUE_MARK[state]} {SHORT_CONDITION_LABEL[key]}")
    return tuple(issues)


def _link(item: CandidateItem) -> str | None:
    return f"/holdings/{item.symbol}" if item.linked else None


def _row(segment: Segment, item: CandidateItem, risk_days: int, today: date) -> CandidateRowView:
    passed = (
        None
        if item.passed_on is None
        else f"－ 見送り {fmt.day_label(item.passed_on, today=today)}"
    )
    earnings = item.earnings
    value = None if item.is_etf else _value_text(segment, item)
    return CandidateRowView(
        symbol=item.symbol,
        name=item.name if item.linked else None,
        href=_link(item),
        value_name=None if value is None else _VALUE_NAME[segment],
        value_text=value,
        coverage_text=None if item.is_etf else _coverage_text(segment, item),
        new_industry_text=_NEW_INDUSTRY_TEXT if item.new_industry else None,
        note_text=_ETF_TEXT if item.is_etf else (None if item.linked else _UNLINKED_TEXT),
        position_text=_position_text(item.position),
        issues=_issues(segment, item),
        earnings_text=None if earnings is None else earnings_day_text(earnings, today=today),
        reason_text=None if earnings is None else earnings_reason_text(earnings, risk_days),
        passed_text=passed,
    )


TOP_COUNT = 10


def linked_symbols(items: Sequence[CandidateItem]) -> tuple[str, ...]:
    """写すティッカー。銘柄の対応を確かめられない行は、別の会社を指しうるので写さない。"""
    return tuple(item.symbol for item in items if item.linked)


def first_linked(items: Sequence[CandidateItem], count: int) -> tuple[CandidateItem, ...]:
    """一覧の上から、写せる会社が `count` になる所まで（間の、対応を確かめられない行も含む）。

    core の先頭にある比べる相手の ETF は、条件で選んだ候補ではないので数えず、入れない。
    """
    shown: list[CandidateItem] = []
    left = count
    for item in items:
        if left == 0:
            break
        if item.is_etf:
            continue
        shown.append(item)
        left -= item.linked
    return tuple(shown)


def has_top(items: Sequence[CandidateItem]) -> bool:
    return len(linked_symbols(first_linked(items, TOP_COUNT))) == TOP_COUNT


def is_all_top(items: Sequence[CandidateItem]) -> bool:
    """上位 10 と全部で、写る銘柄が同じか。一覧に出す数の既定は 10 なので、ふつうは同じになる。"""
    return linked_symbols(items) == linked_symbols(first_linked(items, TOP_COUNT))


def _unknown(found: CandidateList) -> UnknownView:
    stocks = tuple(
        StockUnknownView(
            symbol=item.symbol,
            href=_link(item),
            conditions_text="・".join(
                SHORT_CONDITION_LABEL[key]
                for key in CONDITION_LABEL
                if item.checks.get(key) == Verdict.UNKNOWN.value
            ),
            note_text=None if item.linked else _UNLINKED_TEXT,
        )
        for item in found.unknown
    )
    # core は株価を使わないので、株価を取った後の銘柄の数は出さない
    has_prices = found.segment is not Segment.CORE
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
    found: CandidateList,
    *,
    risk_days: int,
    is_sample: bool = False,
    scenario: str | None = None,
    followup: Summary | None = None,
    today: date | None = None,
) -> ScreeningView:
    """米国株の画面。`scenario` はダミー表示のときだけ渡す（チップのリンクに引き継ぐ）。"""
    day = today_new_york() if today is None else today
    segment = found.segment
    params = {"market": Market.US.value, "segment": segment.value}
    if scenario is not None:
        params["scenario"] = scenario
    listed = sum(1 for item in found.qualified if not item.is_etf)
    rebound = found.rebound is not None and found.rebound.verdict is Verdict.MET
    held_bars, held_note = _held(found)
    top = linked_symbols(first_linked(found.qualified, TOP_COUNT)) if has_top(found.qualified) else ()
    end_text = (
        None
        if found.trade_date is None
        else f"{fmt.day_label(found.trade_date, today=day)}の終値"
    )
    return ScreeningView(
        frame=FrameView(Tab.PICKS, "候補", end_text=end_text, has_hero=True),
        other_market=_other_market(params, Market.JP),
        other_market_note="評価の決まりを作っているところです",
        hero=_hero(found),
        is_sample=is_sample,
        segments=_segments(params, segment),
        caution_text=SEGMENT_CAUTION[segment],
        followup_text=None if is_sample else followup_line(followup, segment, today=day),
        rebound_text=_REBOUND_NOTE if rebound else None,
        limit_text=f"上から {listed} 銘柄を出しています" if found.qualified_total > listed else None,
        order_text=_ORDER_TEXT[segment] if found.qualified else None,
        order_note=_ORDER_NOTE.get(segment) if found.qualified else None,
        value_name=_VALUE_NAME[segment],
        rows=tuple(_row(segment, item, risk_days, day) for item in found.qualified),
        copy_text="" if top and is_all_top(found.qualified) else "\n".join(linked_symbols(found.qualified)),
        copy_line="一覧の全部を、1 行に 1 つずつ"
        if all(item.linked for item in found.qualified)
        else "対応を確かめられない銘柄は写しません",
        top_text="\n".join(top),
        top_line="一覧の上から。良い順ではありません"
        if segment in _ORDER_NOTE
        else "一覧の上から、1 行に 1 つずつ",
        held_bars=held_bars,
        held_note=held_note,
        unknown=_unknown(found) if found.available else None,
        rules=tuple(
            RuleLineView(SHORT_CONDITION_LABEL[key], CONDITION_RULE[key])
            for key in SEGMENT_CONDITIONS[segment]
        ),
    )


def build_japan(segment: Segment) -> ScreeningView:
    """日本株は案内だけ（データを読まない）。"""
    params = {"market": Market.JP.value, "segment": segment.value}
    return ScreeningView(
        frame=FrameView(Tab.PICKS, "候補"),
        other_market=_other_market(params, Market.US),
        other_market_note="条件がそろった銘柄の一覧",
        jp_notice_text=JP_NOTICE_TEXT,
    )
