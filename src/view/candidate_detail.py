"""持っていない銘柄の画面 `/holdings/{ticker}` の組み立て（作り直し② C 部 Task 9）。

節の順は `CLAUDE.md` の表示順。値を集めるのは `src/market/candidate_list.py` で、文と並びはここで決める。
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from urllib.parse import quote, urlencode

from src.analysis.candidates import CandidateState
from src.analysis.judgement import Verdict
from src.analysis.segments import Segment
from src.domain.labels import (
    CONDITION_LABEL,
    CONDITION_RULE,
    SEGMENT_CONDITIONS,
    SEGMENT_LABEL,
)
from src.domain.types import InstrumentStatus
from src.market.candidate_list import CandidateDetail, SegmentCandidate
from src.market.holding_materials import CompanyReport
from src.market.signal_inputs import COMPARE_SYMBOL
from src.storage.instruments_repo import StoredInstrument
from src.storage.models import ClosedTrade
from src.view import format as fmt
from src.view.ai_readings import AiReadingsView
from src.view.financial_trends import FinancialTrendsView
from src.view.holding_detail import FilingView, filing_notes, filing_views
from src.view.material_rows import (
    ETF_NO_COMPANY,
    MaterialRow,
    basis_text,
    company_rows,
)
from src.view.nav import build_nav
from src.view.prompt_page import compare_path
from src.view.screening import check_state_text, earnings_day_text, earnings_reason_text
from src.view.sections import LinkView, NavItem
from src.view.thesis_section import THESIS_EMPTY_TEXT, thesis_rows

NONE_TEXT = "ありません"
NO_PREVIOUS_TEXT = "持っていない銘柄は、前回と比べる記録がありません"
NOT_IN_SET_TEXT = "? 候補の一式に入っていません"
ETF_NO_CONDITIONS = "ETF には個別企業の条件を当てません"
_NO_QUALIFIED = "条件がそろう枠はありません"
_NOT_DECIDED = "条件がそろった枠はありません（判定できない枠があります）"
_EXCLUDED_SUMMARY = "候補の対象に入らない銘柄です"
_ETF_SUMMARY = "ETF です。個別企業の条件は当てません"
_MARKET_ETF_SUMMARY = "市場全体の ETF です。個別企業の条件は当てません"
# 見送れる状態
PASSABLE_STATES = frozenset({CandidateState.QUALIFIED, CandidateState.OVEREXTENDED})
REGISTER_NOTE = "押すと、この銘柄を候補に登録します"


@dataclass(frozen=True)
class ConditionLineView:
    name: str
    state_text: str
    rule: str


@dataclass(frozen=True)
class SegmentConditionsView:
    label: str
    lines: tuple[ConditionLineView, ...]


@dataclass(frozen=True)
class PassButtonView:
    segment: str
    label: str


@dataclass(frozen=True)
class RegisterButtonView:
    """候補に登録して、その画面へ移るボタン。`next_page` は移る先（`filings`・`thesis`・`prompt`）。

    `segment` は登録する枠。None なら登録の側が既定の枠を決める。
    """

    next_page: str
    label: str
    segment: str | None = None


@dataclass(frozen=True)
class CandidateDetailView:
    ticker: str
    name: str
    nav: tuple[NavItem, ...]
    summary_text: str
    error_text: str | None
    links: tuple[LinkView, ...]
    ask_note: str | None  # どの枠の候補として聞くか（登録してある個別株だけ）
    compare_links: tuple[LinkView, ...]  # 今持っている乗換戦略の銘柄ごと
    register_action: str
    register_buttons: tuple[RegisterButtonView, ...]  # 登録の無い個別株だけ
    register_note: str
    pass_action: str
    pass_buttons: tuple[PassButtonView, ...]
    good: tuple[str, ...]
    cautions: tuple[str, ...]
    changes_text: str
    next_lines: tuple[str, ...]
    show_thesis: bool  # 登録してある銘柄だけ
    thesis_rows: tuple[tuple[str, str], ...]
    thesis_empty_text: str | None
    conditions: tuple[SegmentConditionsView, ...]
    conditions_note: str | None
    materials: tuple[MaterialRow, ...]
    materials_basis: str | None
    materials_etf_text: str | None
    show_filings: bool
    filings_since_text: str | None
    filings: tuple[FilingView, ...]
    filings_notes: tuple[str, ...]
    financial_trends: FinancialTrendsView
    ai_readings: AiReadingsView | None  # 登録してある個別株だけ
    trade_lines: tuple[str, ...]
    pass_lines: tuple[str, ...]
    undo_action: str | None


def _day(value: date) -> str:
    return f"{value.year}/{value.month}/{value.day}"


def _undecided(item: SegmentCandidate) -> bool:
    """条件がそろうかを決められない枠。そろわない条件が 1 つでもあれば、決まっている。"""
    if item.state is None:
        return Verdict.UNMET.value not in item.checks.values()
    return item.state is CandidateState.UNKNOWN


def _summary(found: CandidateDetail) -> str:
    if found.is_etf:
        return _MARKET_ETF_SUMMARY if found.ticker == COMPARE_SYMBOL else _ETF_SUMMARY
    if found.excluded:
        return _EXCLUDED_SUMMARY
    met = [s for s in found.segments if s.state is CandidateState.QUALIFIED]
    if not met:
        return _NOT_DECIDED if any(_undecided(s) for s in found.segments) else _NO_QUALIFIED
    labels = "・".join(SEGMENT_LABEL[s.segment] for s in met)
    day = next((s.trade_date for s in met if s.trade_date is not None), None)
    on = "" if day is None else f"（{fmt.slash_day(day)} の引け）"
    return f"{labels}の条件がそろっています{on}"


def _conditions(found: CandidateDetail) -> tuple[SegmentConditionsView, ...]:
    views = []
    for item in found.segments:
        lines = []
        for key in SEGMENT_CONDITIONS[item.segment]:
            state = item.checks.get(key)
            # 「株価」は、確かめられないときだけ一式に入る鍵
            if state is None and (key == "price" or item.state is not None):
                continue
            text = NOT_IN_SET_TEXT if state is None else check_state_text(key, state)
            lines.append(ConditionLineView(CONDITION_LABEL[key], text, CONDITION_RULE[key]))
        views.append(SegmentConditionsView(SEGMENT_LABEL[item.segment], tuple(lines)))
    return tuple(views)


def _marks(found: CandidateDetail) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """（良い点, 注意点）。そろった条件と、それ以外の条件。"""
    good: list[str] = []
    cautions: list[str] = []
    met = check_state_text("", Verdict.MET.value)
    for segment in _conditions(found):
        for line in segment.lines:
            text = f"{segment.label}・{line.name}：{line.state_text}"
            (good if line.state_text == met else cautions).append(text)
    return tuple(good), tuple(cautions)


def _default_segment(found: CandidateDetail, instrument: StoredInstrument | None) -> Segment | None:
    """登録の画面に入れておく枠。そろった枠 → 上がりすぎの枠 → 登録してある枠。

    2 つ以上の枠がそろうときは入れない（枠ごとに売りの決まりが違うので、選んでもらう）。
    """
    for state in (CandidateState.QUALIFIED, CandidateState.OVEREXTENDED):
        matched = [item.segment for item in found.segments if item.state is state]
        if matched:
            return matched[0] if len(matched) == 1 else None
    return None if instrument is None else instrument.segment


def register_segment(found: CandidateDetail) -> Segment:
    """ボタン 1 つで登録するときの枠。登録の画面に入れておく枠が決まらなければ、育成戦略。"""
    return _default_segment(found, None) or Segment.MULTIBAGGER


def _register_buttons(
    found: CandidateDetail, instrument: StoredInstrument | None
) -> tuple[RegisterButtonView, ...]:
    if found.is_etf or instrument is not None:
        return ()
    buttons = [RegisterButtonView("filings", "資料を読む（候補に登録して開く）▸")]
    if register_segment(found) is Segment.MULTIBAGGER:
        buttons.append(RegisterButtonView("thesis", "仮説を作る（候補に登録して開く）▸"))
    # 枠で論点が変わるので、どの枠の目で聞くかを押すときに選んでもらう
    asked = [item.segment for item in found.segments if item.state in PASSABLE_STATES]
    for segment in asked or [register_segment(found)]:
        label = f"AI に聞く（{SEGMENT_LABEL[segment]}の候補に登録して開く）▸"
        buttons.append(RegisterButtonView("prompt", label, segment.value))
    return tuple(buttons)


def _reading_links(found: CandidateDetail, instrument: StoredInstrument) -> tuple[LinkView, ...]:
    """登録してある個別株の「資料を読む」「仮説を作る」「AI に聞く」。"""
    if found.is_etf:
        return ()
    base = f"/holdings/{quote(found.ticker, safe='')}"
    links = [LinkView("資料を読む ▸", f"{base}/filings")]
    if instrument.segment is Segment.MULTIBAGGER:
        links.append(LinkView("仮説を作る ▸", f"{base}/thesis"))
    links.append(LinkView("AI に聞く ▸", f"{base}/prompt"))
    return tuple(links)


def _ask_note(found: CandidateDetail, instrument: StoredInstrument | None) -> str | None:
    if found.is_etf or instrument is None:
        return None
    label = SEGMENT_LABEL[instrument.segment]
    return f"AI には{label}の候補として聞きます。枠は、銘柄の編集で変えられます"


def _compare_links(
    found: CandidateDetail, instrument: StoredInstrument | None, held_rotation: Sequence[str]
) -> tuple[LinkView, ...]:
    """乗換戦略の候補になりうる個別株だけに出す、今持っている乗換戦略の銘柄との比べ。"""
    if found.is_etf:
        return ()
    registered = instrument is not None and instrument.segment is Segment.ROTATION
    matched = any(
        item.segment is Segment.ROTATION and item.state in PASSABLE_STATES
        for item in found.segments
    )
    if not (registered or matched):
        return ()
    return tuple(
        LinkView(f"今の {held} と比べる ▸", compare_path(held, found.ticker))
        for held in held_rotation
    )


def _links(found: CandidateDetail, instrument: StoredInstrument | None) -> tuple[LinkView, ...]:
    query = {"ticker": found.ticker, "name": found.name}
    segment = _default_segment(found, instrument)
    if segment is not None:
        query["segment"] = segment.value
    params = urlencode(query)
    if instrument is None:
        return (
            LinkView("候補に登録する", f"/settings/instruments/new/candidate?{params}"),
            LinkView("持ち始めた", f"/settings/instruments/new/holding?{params}"),
        )
    if instrument.status is not InstrumentStatus.CANDIDATE:
        return ()
    return (
        LinkView("持ち始めた", f"/settings/instruments/{instrument.id}/hold"),
        LinkView("銘柄を編集する", f"/settings/instruments/{instrument.id}/edit"),
        *_reading_links(found, instrument),
    )


def _trade_lines(trade: ClosedTrade | None) -> tuple[str, ...]:
    if trade is None:
        return ()
    detail = SEGMENT_LABEL[Segment(trade.segment)]
    if trade.entry_date is not None:
        detail = f"買った日 {_day(trade.entry_date)}・{detail}"
    lines = [f"{_day(trade.exit_date)} に売りました（{detail}）"]
    entry, exit_price = trade.entry_value_at_exit_micros, trade.exit_price_micros
    if entry and exit_price is not None:
        change = (Decimal(exit_price) / Decimal(entry) - 1) * 100
        lines.append(f"買ってから {fmt.signed_percent(change)}")
    return tuple(lines)


def build_candidate_detail(
    found: CandidateDetail,
    *,
    risk_days: int,
    instrument: StoredInstrument | None,
    report: CompanyReport,
    trends: FinancialTrendsView,
    sec_through: date | None,
    ai_readings: AiReadingsView | None = None,
    held_rotation: Sequence[str] = (),
    error: str | None = None,
) -> CandidateDetailView:
    """`held_rotation` は、今持っている乗換戦略の個別株の ticker。"""
    base = f"/candidates/{quote(found.ticker, safe='')}/pass"
    good, cautions = _marks(found)
    next_lines: list[str] = []
    if found.earnings is not None:
        next_lines.append(earnings_day_text(found.earnings))
        reason = earnings_reason_text(found.earnings, risk_days)
        if reason is not None:
            next_lines.append(reason)
            cautions = (*cautions, reason)

    materials = report.materials
    since = materials.company.basis_period_end
    filings: tuple[FilingView, ...] = ()
    notes: tuple[str, ...] = ()
    if not found.is_etf:
        filings = filing_views(report.cik, report.filings)
        notes = filing_notes(
            bool(filings), filings_from=report.filings_from, sec_through=sec_through, since=since
        )

    return CandidateDetailView(
        ticker=found.ticker,
        name=found.name,
        nav=build_nav("/screening"),
        summary_text=_summary(found),
        error_text=error,
        links=_links(found, instrument),
        ask_note=_ask_note(found, instrument),
        compare_links=_compare_links(found, instrument, held_rotation),
        register_action=f"/candidates/{quote(found.ticker, safe='')}/register",
        register_buttons=_register_buttons(found, instrument),
        register_note=REGISTER_NOTE,
        pass_action=base,
        pass_buttons=tuple(
            PassButtonView(s.segment.value, f"{SEGMENT_LABEL[s.segment]}の候補として見送る")
            for s in found.segments
            if s.state in PASSABLE_STATES
        ),
        good=good,
        cautions=cautions,
        changes_text=NO_PREVIOUS_TEXT,
        next_lines=tuple(next_lines),
        show_thesis=instrument is not None,
        thesis_rows=() if instrument is None else thesis_rows(instrument),
        thesis_empty_text=THESIS_EMPTY_TEXT,
        conditions=_conditions(found),
        conditions_note=ETF_NO_CONDITIONS if found.is_etf else None,
        materials=company_rows(materials),
        materials_basis=basis_text(materials),
        materials_etf_text=ETF_NO_COMPANY if found.is_etf else None,
        show_filings=not found.is_etf,
        filings_since_text=None if since is None else f"{fmt.ymd(since)} より後の分",
        filings=filings,
        filings_notes=notes,
        financial_trends=trends,
        ai_readings=ai_readings,
        trade_lines=_trade_lines(found.trade),
        pass_lines=tuple(
            f"{_day(p.passed_on)} に{SEGMENT_LABEL[p.segment]}の候補を見送り" for p in found.passes
        ),
        undo_action=f"{base}/{found.passes[0].id}/undo" if found.passes else None,
    )
