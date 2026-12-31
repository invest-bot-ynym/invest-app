"""持っていない銘柄の画面 `/holdings/{ticker}` の組み立て（作り直し② C 部 Task 9）。

形は `docs/design/2026-12-25-p4-parts.md` の 3-4。値を集めるのは `src/market/candidate_list.py` で、文と並びはここで決める。
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from fractions import Fraction
from urllib.parse import quote, urlencode

from src.analysis.candidates import CANDIDATES_VERSION, CandidateState, PricePosition
from src.analysis.judgement import Verdict
from src.analysis.segments import Segment
from src.domain.gauge import Cell
from src.domain.labels import CONDITION_RULE, SEGMENT_CONDITIONS, SEGMENT_LABEL
from src.domain.scene_questions import BEFORE_BUYING
from src.domain.types import InstrumentStatus, SecurityKind
from src.market.candidate_list import (
    CandidateDetail,
    Earnings,
    EarningsSource,
    SegmentCandidate,
)
from src.market.holding_materials import CompanyReport, HoldingMaterials
from src.market.signal_inputs import COMPARE_SYMBOL
from src.market.us_market_time import to_new_york
from src.storage.input_facts import InputFacts
from src.storage.instruments_repo import StoredInstrument
from src.storage.models import ClosedTrade
from src.view import format as fmt
from src.view.ai_readings import AiReadingsView
from src.view.financial_trends import FinancialTrendsView
from src.view.hero import HeroLine, HeroView, count_gauge
from src.view.inputs import InputLinkView, input_link
from src.view.nav import ASK_LABEL, ASK_PATH, FrameView, Tab, prompt_href
from src.view.prompt_page import compare_path
from src.view.scale import ScaleState, ScaleView, company_scales, position_scales
from src.view.screening import (
    NEAR_LIMIT_TEXT,
    SHORT_CONDITION_LABEL,
    earnings_reason_text,
    today_new_york,
)
from src.view.signal_evidence import FilingView, filing_notes, filing_views
from src.view.thesis_section import thesis_rows

NOT_IN_SET_TEXT = "候補のデータに入っていません"
OLD_RULES_TEXT = "候補のデータが前の決まりのものです（次の毎日の更新で替わります）"
_NOT_A_BUY_SIGNAL = "買いの合図ではありません"
_EXCLUDED_TEXT = "候補の対象に入らない銘柄です"
_ETF_TEXT = "ETF です。個別企業の条件は当てません"
_MARKET_ETF_TEXT = "市場全体の ETF です。個別企業の条件は当てません"
_REGISTER_LINE = "候補に登録して開きます"
_OVEREXTENDED_NOTE = "上がりすぎ"
# 見送れる状態
PASSABLE_STATES = frozenset({CandidateState.QUALIFIED, CandidateState.OVEREXTENDED})

_MARKS: dict[str, tuple[str, Cell]] = {
    Verdict.MET.value: ("✓", Cell.CLEAR),
    Verdict.UNMET.value: ("×", Cell.OFF),
    Verdict.UNKNOWN.value: ("?", Cell.WAIT),
}


@dataclass(frozen=True)
class ConditionLineView:
    mark: str
    name: str
    rule: str
    cell: Cell
    note: str = ""


@dataclass(frozen=True)
class SegmentConditionsView:
    label: str
    lines: tuple[ConditionLineView, ...]

    @property
    def met(self) -> int:
        return sum(line.cell is Cell.CLEAR for line in self.lines)

    @property
    def is_blind(self) -> bool:
        """どの条件も、まだ判定できない。"""
        return all(line.cell is Cell.WAIT for line in self.lines)

    @property
    def count_text(self) -> str:
        """「2/3」。全部判定できないときは「?」（0/3 と書くと、条件を満たさない銘柄に見える）。"""
        return "?" if self.is_blind else f"{self.met}/{len(self.lines)}"


@dataclass(frozen=True)
class PositionView:
    """株価の位置。値段は出さない（候補の一式に終値を置かない）。"""

    end_text: str  # いつの終値か
    scales: tuple[ScaleView, ...]
    stop_text: str | None  # rotation の損切り線が、1 日の値動きの何倍か


@dataclass(frozen=True)
class EarningsView:
    days: int | None  # あと何日か。日が分からない・過ぎたときは None
    date_text: str | None


@dataclass(frozen=True)
class PassButtonView:
    segment: str
    label: str


@dataclass(frozen=True)
class OperationView:
    """押せる板 1 枚。`href` があれば画面を移る。無ければ、候補に登録して `next_page` へ移るボタン。

    `segment` は登録する枠。None なら登録の側が既定の枠を決める。
    """

    text: str
    line: str
    icon: str
    href: str | None = None
    next_page: str | None = None
    segment: str | None = None


@dataclass(frozen=True)
class CandidateDetailView:
    ticker: str
    name: str
    frame: FrameView
    hero: HeroView
    is_etf: bool
    error_text: str | None
    cautions: tuple[str, ...]
    conditions: tuple[SegmentConditionsView, ...]
    position: PositionView | None  # 候補の一式に無い銘柄は None
    scales: tuple[ScaleView, ...]
    basis_text: str | None
    financial_trends: FinancialTrendsView
    filings_since_text: str | None
    filings: tuple[FilingView, ...]
    filings_notes: tuple[str, ...]
    earnings: EarningsView | None  # ETF は None
    question: str | None  # 買う前の、自分への質問（ETF は None）
    asks: tuple[OperationView, ...]  # 主役のすぐ下の「AI 解説」の板（ETF には無い）
    input: InputLinkView | None  # 登録してある銘柄の「入力」の板
    main_operations: tuple[OperationView, ...]  # 登録が無い銘柄の、候補の登録・購入の記録
    research_operations: tuple[OperationView, ...]  # 決算の資料
    other_operations: tuple[OperationView, ...]  # 仮説・比べ
    register_action: str
    pass_action: str
    pass_buttons: tuple[PassButtonView, ...]
    undo_action: str | None
    ai_readings: AiReadingsView | None  # 登録してある個別株だけ
    thesis_rows: tuple[tuple[str, str], ...]
    thesis_empty_text: str | None  # この画面では、書いてあるときだけメモを出す
    trade_lines: tuple[str, ...]
    pass_lines: tuple[str, ...]


def _conditions(found: CandidateDetail) -> tuple[SegmentConditionsView, ...]:
    """枠ごとの条件。そろった数の割合が高い順（同じなら、枠の順）。"""
    views = []
    for item in found.segments:
        lines = []
        for key in SEGMENT_CONDITIONS[item.segment]:
            state = item.checks.get(key)
            # 「株価」は、確かめられないときだけ一式に入る鍵
            if state is None and (key == "price" or item.state is not None):
                continue
            if state is None:
                old = item.rules_version != CANDIDATES_VERSION
                mark, cell, note = "?", Cell.WAIT, OLD_RULES_TEXT if old else NOT_IN_SET_TEXT
            else:
                mark, cell = _MARKS[state]
                over = key == "not_overextended" and state == Verdict.UNMET.value
                near = key == "not_overextended" and item.position.is_near_limit
                note = _OVEREXTENDED_NOTE if over else NEAR_LIMIT_TEXT if near else ""
            lines.append(
                ConditionLineView(mark, SHORT_CONDITION_LABEL[key], CONDITION_RULE[key], cell, note)
            )
        views.append(SegmentConditionsView(SEGMENT_LABEL[item.segment], tuple(lines)))
    return tuple(
        sorted(views, key=lambda v: -Fraction(v.met, len(v.lines)) if v.lines else Fraction(0))
    )


def _position(found: CandidateDetail, *, stop_pct: int, today: date) -> PositionView | None:
    """一式の株価の位置。どの枠の行も同じ株価から作るので、最初に見つかった行のものを出す。"""
    item = next((s for s in found.segments if s.trade_date and s.position != PricePosition()), None)
    if item is None or item.trade_date is None:
        return None
    in_rotation = any(
        s.segment is Segment.ROTATION and s.position != PricePosition() for s in found.segments
    )
    stop_text = None
    if in_rotation and item.position.daily_move:
        times = Decimal(stop_pct * 10) / item.position.daily_move
        stop_text = f"損切り線（買値の {fmt.MINUS}{stop_pct}%）は、1 日の値動きの {times:.1f} 倍です"
    return PositionView(
        f"{fmt.day_label(item.trade_date, today=today)}の終値",
        position_scales(item.position, has_lines=in_rotation),
        stop_text,
    )


def _trade_day(segments: Sequence[SegmentCandidate]) -> date | None:
    """条件を決めた一式の取引日。前の決まりの一式は、条件に使っていないので数えない。"""
    days = (s.trade_date for s in segments if s.rules_version == CANDIDATES_VERSION)
    return next((day for day in days if day is not None), None)


def _hero(
    found: CandidateDetail, conditions: Sequence[SegmentConditionsView], today: date
) -> HeroView:
    name = f"{found.ticker} {found.name}".strip()
    if found.is_etf:
        text = _MARKET_ETF_TEXT if found.ticker == COMPARE_SYMBOL else _ETF_TEXT
        return HeroView(
            view="close",
            title=f"{name}　ETF",
            gauges=(count_gauge((Cell.OFF,)),),
            symbol="",
            word="ETF",
            lines=(HeroLine(text),),
            is_part=True,
        )
    front = conditions[0]
    cells = {line.cell for line in front.lines}
    if cells <= {Cell.CLEAR}:
        symbol, word = "", "条件がそろった"
    elif Cell.OFF in cells:
        symbol, word = "", "そろわない条件がある"
    elif front.is_blind:
        symbol, word = "?", "判定できない"
    else:
        symbol, word = "?", "判定できない条件がある"
    lines = [HeroLine(_NOT_A_BUY_SIGNAL)]
    if found.excluded:
        lines.append(HeroLine(_EXCLUDED_TEXT))
    day = _trade_day(found.segments)
    return HeroView(
        view="rack",
        title=f"{name}　{word}",
        gauges=tuple(
            count_gauge([line.cell for line in view.lines], tag=f"{view.label} {view.count_text}")
            for view in conditions
        ),
        symbol=symbol,
        word=word,
        number=None if front.is_blind else front.count_text,
        number_label=f"{front.label}の条件",
        sentence="データが足りません" if front.is_blind else None,
        lines=tuple(lines),
        date_text=None if day is None else f"{fmt.day_label(day, today=today)}の終値で判定",
        is_part=True,
    )


def _earnings_view(value: Earnings, today: date) -> EarningsView:
    if value.day is None:
        return EarningsView(None, None)
    suffix = "・入力した日" if value.source is EarningsSource.ENTERED else "ごろ"
    days = (value.day - today).days
    return EarningsView(
        days if days >= 0 else None, f"{fmt.day_label(value.day, today=today)}{suffix}"
    )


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
    """ボタン 1 つで登録するときの枠。登録の画面に入れておく枠が決まらなければ、multibagger。"""
    return _default_segment(found, None) or Segment.MULTIBAGGER


def _main_operations(
    found: CandidateDetail, instrument: StoredInstrument | None
) -> tuple[OperationView, ...]:
    query = {"ticker": found.ticker, "name": found.name}
    segment = _default_segment(found, instrument)
    if segment is not None:
        query["segment"] = segment.value
    query["kind"] = (SecurityKind.ETF if found.is_etf else SecurityKind.STOCK).value
    params = urlencode(query)
    buy_line = "買った日と値段を残します"
    if instrument is None:
        return (
            OperationView(
                "候補に登録",
                "見張る銘柄に加えます",
                "add",
                href=f"/settings/instruments/new/candidate?{params}",
            ),
            OperationView(
                "購入の記録", buy_line, "check", href=f"/settings/instruments/new/holding?{params}"
            ),
        )
    return ()  # 登録してある銘柄は、購入の記録も「入力」の画面から


def _research_operations(
    found: CandidateDetail, instrument: StoredInstrument | None
) -> tuple[OperationView, ...]:
    """決算の資料への入口。登録の無い個別株は、候補に登録してから開く。"""
    if found.is_etf:
        return ()
    base = f"/holdings/{quote(found.ticker, safe='')}"
    if instrument is not None:
        if instrument.status is not InstrumentStatus.CANDIDATE:
            return ()
        return (OperationView("決算の資料", "質問と答えのメモ", "file", href=f"{base}/filings"),)
    return (OperationView("決算の資料", _REGISTER_LINE, "file", next_page="filings"),)


def _asks(
    found: CandidateDetail, instrument: StoredInstrument | None
) -> tuple[OperationView, ...]:
    """AI 解説への入口。登録の無い個別株は、候補に登録してから開く。

    枠で論点が変わるので、どの枠の候補として頼むかを板に書く。登録の前は、枠ごとに板を分けて選んでもらう。
    そろった枠が無いときは、3 つの枠を全部並べる（1 つに決めると、rotation の一覧から開いた銘柄が multibagger で登録される）。
    """
    if found.is_etf:
        return ()
    if instrument is not None:
        line = f"{SEGMENT_LABEL[instrument.segment]} の候補として頼みます"
        return (OperationView(ASK_LABEL, line, "ask", href=prompt_href(instrument.ticker)),)
    asked = [item.segment for item in found.segments if item.state in PASSABLE_STATES]
    return tuple(
        OperationView(
            ASK_LABEL,
            f"{SEGMENT_LABEL[segment]} の候補に登録して開きます",
            "ask",
            next_page="prompt",
            segment=segment.value,
        )
        for segment in asked or Segment
    )


def _compare_operations(
    found: CandidateDetail, instrument: StoredInstrument | None, held_rotation: Sequence[str]
) -> tuple[OperationView, ...]:
    """rotation の候補になりうる個別株だけに出す、今持っている rotation の銘柄との比べ。"""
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
        OperationView(
            f"{held} と比べる",
            "今の rotation の銘柄と材料を並べます",
            "scales",
            href=compare_path(held, found.ticker),
        )
        for held in held_rotation
    )


def _other_operations(
    found: CandidateDetail, instrument: StoredInstrument | None, held_rotation: Sequence[str]
) -> tuple[OperationView, ...]:
    """仮説（まだ登録していない、multibagger になる個別株）と比べ。登録した後の仮説は「入力」の画面から。"""
    thesis: tuple[OperationView, ...] = ()
    if (
        not found.is_etf
        and instrument is None
        and register_segment(found) is Segment.MULTIBAGGER
    ):
        thesis = (OperationView("仮説を作る", _REGISTER_LINE, "target", next_page="thesis"),)
    return (*thesis, *_compare_operations(found, instrument, held_rotation))


def _trade_lines(trade: ClosedTrade | None, today: date) -> tuple[str, ...]:
    if trade is None:
        return ()
    detail = SEGMENT_LABEL[Segment(trade.segment)]
    if trade.entry_date is not None:
        detail = f"買った日 {fmt.day_label(trade.entry_date, today=today)}・{detail}"
    entry, exit_price = trade.entry_value_at_exit_micros, trade.exit_price_micros
    # 入れた売値も出す（打ち間違いに、ここで気づけるように）
    price = "" if exit_price is None else f"、1 株 {fmt.unit_price(Decimal(exit_price) / 1_000_000)} で"
    lines = [f"{fmt.day_label(trade.exit_date, today=today)}に{price}売りました", detail]
    if entry and exit_price is not None:
        change = (Decimal(exit_price) / Decimal(entry) - 1) * 100
        lines.append(f"買ってから {fmt.signed_percent(change)}")
    return tuple(lines)


def _scales(
    materials: HoldingMaterials, instrument: StoredInstrument | None
) -> tuple[ScaleView, ...]:
    """会社の材料。全部の値が無いときは、空のものさしを並べず、呼び出し側が 1 文にする。"""
    scales = company_scales(materials, None if instrument is None else instrument.segment)
    return () if all(item.state is ScaleState.UNKNOWN for item in scales) else scales


def _basis_text(materials: HoldingMaterials, today: date) -> str | None:
    """会社の材料がいつの決算のものか。"""
    end, accepted = materials.company.basis_period_end, materials.company.basis_accepted
    if materials.is_etf or end is None or accepted is None:
        return None
    filed = fmt.day_label(to_new_york(accepted).date(), today=today)
    return f"{fmt.day_label(end, today=today)}までの決算・{filed}提出"


def build_candidate_detail(
    found: CandidateDetail,
    *,
    risk_days: int,
    stop_pct: int,
    instrument: StoredInstrument | None,
    report: CompanyReport,
    trends: FinancialTrendsView,
    sec_through: date | None,
    ai_readings: AiReadingsView | None = None,
    held_rotation: Sequence[str] = (),
    error: str | None = None,
    today: date | None = None,
) -> CandidateDetailView:
    """`held_rotation` は、今持っている rotation の個別株の ticker。`stop_pct` は rotation の損切り線の設定値。"""
    day = today_new_york() if today is None else today
    base = f"/candidates/{quote(found.ticker, safe='')}/pass"
    conditions = _conditions(found)
    if instrument is not None:  # 登録してある銘柄は、一覧や入力の画面と同じ名前で呼ぶ
        found = replace(found, name=instrument.name)

    cautions: tuple[str, ...] = ()
    if found.earnings is not None:
        reason = earnings_reason_text(found.earnings, risk_days)
        if reason is not None:
            cautions = (reason.removeprefix("! "),)

    materials = report.materials
    since = materials.company.basis_period_end
    filings: tuple[FilingView, ...] = ()
    notes: tuple[str, ...] = ()
    if not found.is_etf:
        filings = filing_views(report.cik, report.filings, today=day)
        notes = filing_notes(
            bool(filings),
            filings_from=report.filings_from,
            sec_through=sec_through,
            since=since,
            today=day,
        )

    return CandidateDetailView(
        ticker=found.ticker,
        name=found.name,
        frame=FrameView(
            Tab.PICKS,
            found.name,
            back_href="/screening",
            ticker=found.ticker,
            # 本文を作れるのは、登録してある個別株だけ
            ask_href=ASK_PATH
            if instrument is None or found.is_etf
            else prompt_href(instrument.ticker),
            has_hero=True,
        ),
        hero=_hero(found, conditions, day),
        is_etf=found.is_etf,
        error_text=error,
        cautions=cautions,
        conditions=conditions,
        position=_position(found, stop_pct=stop_pct, today=day),
        scales=_scales(materials, instrument),
        basis_text=_basis_text(materials, day),
        financial_trends=trends,
        filings_since_text=None
        if since is None
        else f"{fmt.day_label(since, today=day)}より後の分",
        filings=filings,
        filings_notes=notes,
        earnings=None if found.earnings is None else _earnings_view(found.earnings, day),
        question=None if found.is_etf else BEFORE_BUYING,
        asks=_asks(found, instrument),
        input=None if instrument is None else input_link(instrument, InputFacts(), today=day),
        main_operations=_main_operations(found, instrument),
        research_operations=_research_operations(found, instrument),
        other_operations=_other_operations(found, instrument, held_rotation),
        register_action=f"/candidates/{quote(found.ticker, safe='')}/register",
        pass_action=base,
        pass_buttons=tuple(
            PassButtonView(s.segment.value, f"{SEGMENT_LABEL[s.segment]} の候補として見送る")
            for s in found.segments
            if s.state in PASSABLE_STATES
        ),
        undo_action=f"{base}/{found.passes[0].id}/undo" if found.passes else None,
        ai_readings=ai_readings,
        thesis_rows=() if instrument is None else thesis_rows(instrument),
        thesis_empty_text=None,
        trade_lines=_trade_lines(found.trade, day),
        pass_lines=tuple(
            f"{fmt.day_label(p.passed_on, today=day)}に {SEGMENT_LABEL[p.segment]} の候補を見送り"
            for p in found.passes
        ),
    )
