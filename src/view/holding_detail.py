"""銘柄の詳細 `/holdings/{ticker}` の組み立て。

節の順は `CLAUDE.md` の表示順（主役＝30 秒要約 → 良い変化 → 注意点 → 前回比 → 次の決算 → 根拠 →
AI 解説 → メモ → 操作 → 過去の合図）。形は `docs/design/2026-12-25-p4-parts.md` の 3-2。
状態・値・文・並びの順はここで決め、テンプレートは並べるだけにする。
DB もテンプレートも触らない（読むのは `src/routes/holdings.py`）。
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date
from fractions import Fraction

from src.analysis.segments import Segment
from src.analysis.signals import (
    SELL_KINDS,
    SignalKind,
    thesis_broken,
    thesis_stalled,
)
from src.analysis.thesis_checks import ThesisNumbers, quarters_since
from src.charts.period import ChartPeriod
from src.charts.price_chart import LineKind, RefLine
from src.charts.types import PriceBarInput
from src.domain.clock import JST
from src.domain.labels import SEGMENT_LABEL, SIGNAL_KIND_LABEL
from src.domain.scene_questions import SIGNAL_QUESTION
from src.domain.signal_board import (
    ASKABLE_KINDS,
    Action,
    ActionRank,
    ShownState,
    actions_for,
    build_board,
)
from src.domain.types import Holding, SecurityKind, Settings
from src.market.holding_materials import HoldingMaterials
from src.market.us_market_time import to_new_york
from src.storage.input_facts import InputFacts, asks_earnings
from src.storage.instruments_repo import StoredInstrument
from src.storage.signals_repo import StoredEvaluation, StoredEvent
from src.storage.theses_repo import StoredThesis
from src.view import format as fmt
from src.view.ai_readings import AiReadingsView
from src.view.entry_values import detail_entry_rows
from src.view.financial_trends import FinancialTrendsView
from src.view.hero import HeroView, detail_hero
from src.view.inputs import InputLinkView, input_link
from src.view.material_rows import CORE_PRECURSOR_NOTE
from src.view.nav import FrameView, Tab, prompt_href
from src.view.price_charts import PriceChartsView, build_price_charts
from src.view.scale import ScaleView, dividend_scales, growth_scales, price_scales
from src.view.sections import LinkView
from src.view.signal_evidence import (
    THESIS_OFF_TEXT,
    SignalEvidenceView,
    build_evidence,
    is_unset,
    waiting_note,
)
from src.view.signal_text import action_text, recovered_text, undecided_text
from src.view.thesis_scales import WatchItem, watch_items
from src.view.thesis_section import thesis_rows
from src.view.turns import TurnView, build_turn, evidence_of, state_pairs

KIND_TEXT = {
    SecurityKind.STOCK: "個別株",
    SecurityKind.ETF: "ETF",
}

NONE_TEXT = "ありません"
NEW_HIGH_TEXT = "買ってからの高値を更新しました"
NO_PREVIOUS_TEXT = "前の判定がまだありません"
THESIS_LINE = "仮説の崩れ・仮説の停滞：仮説が未設定です"
ETF_NO_COMPANY = "ETF なので、会社の材料はありません"
NO_EARNINGS_TEXT = "? 次の決算日が、まだです"

_MICROS = 1_000_000
_STATE_WORD = {
    "fired": "合図あり",
    "clear": "合図なし",
    "unknown": "判定できない",
    "waiting": "判定待ち",  # 仮説の合図が決算を待っている行（保存した状態は unknown）
}
_DECISION_TEXT = {"keep": "持ち続ける", "sell": "売ることにした"}


@dataclass(frozen=True)
class DecisionView:
    """合図 1 つへの判断。`is_hero` の合図の文は主役が言うので、画面では繰り返さない。"""

    name: str
    is_hero: bool
    what: str
    next_step: str
    reason: str
    note: str | None
    path: str
    is_sold: bool  # 「売る」と決めてあり、あとは売却を記録するだけ
    current_text: str | None  # いまの判断
    ask: LinkView | None = None  # AI に聞く画面か、もう聞いた読みへ
    question: str | None = None  # 決める前の、自分への質問


@dataclass(frozen=True)
class CautionView:
    text: str
    note: str | None = None


@dataclass(frozen=True)
class ThesisView:
    what_grows: str | None = None  # None は未設定
    basis_text: str = ""
    items: tuple[WatchItem, ...] = ()
    wait_text: str | None = None


@dataclass(frozen=True)
class ChangesView:
    message: str | None = None  # 前の行が無いとき
    turn: TurnView | None = None
    states: tuple[str, ...] = ()


@dataclass(frozen=True)
class NextEarningsView:
    """次の決算まで。`days` は今日なら 0、決算日がまだなら None（`day_text` にその文）。"""

    days: int | None
    day_text: str


@dataclass(frozen=True)
class MaterialGroupView:
    name: str
    scales: tuple[ScaleView, ...]


@dataclass(frozen=True)
class PastSignalView:
    kind_text: str
    span_text: str
    decision_text: str


@dataclass(frozen=True)
class DetailView:
    ticker: str
    name: str
    frame: FrameView
    hero: HeroView
    entry_rows: tuple[tuple[str, str], ...]
    decisions: tuple[DecisionView, ...]
    decisions_title: str
    sold_path: str
    input: InputLinkView  # 打ち込む欄への、ただ 1 つの入口
    improvements: tuple[str, ...]
    no_improvement_text: str  # 良い変化が空のときの文（「無い」と「まだ比べられない」を分ける）
    cautions: tuple[CautionView, ...]
    changes: ChangesView
    next_earnings: NextEarningsView | None  # 決算日を入れてもらう銘柄だけ
    thesis_rows: tuple[tuple[str, str], ...]
    charts: PriceChartsView
    evidence_day_text: str | None
    evidence_note: str | None
    evidence: tuple[SignalEvidenceView, ...]
    materials: tuple[MaterialGroupView, ...]
    materials_basis: str | None
    materials_note: str | None
    financial_trends: FinancialTrendsView
    ai_readings: AiReadingsView
    past_signals: tuple[PastSignalView, ...]
    filings_path: str | None = None  # 「決算の資料」の行き先（個別株だけ）
    thesis: ThesisView | None = None


# ---- 仮説 ----


def _wait_text(
    thesis: StoredThesis, now: ThesisNumbers | None, period_end: date | None, *, enabled: bool
) -> str | None:
    """決算を待っている間の文。待ちかどうかは、判定と同じ関数で決める。"""
    if not enabled:
        return THESIS_OFF_TEXT
    if now is None or period_end is None:
        return None
    reports = quarters_since(thesis.basis_period_end, period_end)
    broken = thesis_broken(thesis.baseline, now, reports=reports, values=thesis.values)
    if broken.evidence.get("waiting") == "next":
        return "次の決算を待っています"
    stalled = thesis_stalled(thesis.baseline, now, reports=reports, values=thesis.values)
    if stalled.evidence.get("waiting") == "fourth":
        return f"仮説の停滞は、4 つ目の決算を待っています（今は {reports} つ目）"
    return None


def _thesis_view(
    stored: StoredInstrument,
    thesis: StoredThesis | None,
    now: ThesisNumbers | None,
    period_end: date | None,
    *,
    enabled: bool,
) -> ThesisView | None:
    """multibagger だけ。作る・作り直すのは「入力」の画面から。"""
    if stored.segment is not Segment.MULTIBAGGER:
        return None
    if thesis is None:
        return ThesisView()
    return ThesisView(
        what_grows=thesis.what_grows,
        basis_text=f"{_period_text(thesis.basis_period_end)}の決算から",
        items=watch_items(thesis.baseline, now, thesis.values),
        wait_text=_wait_text(thesis, now, period_end, enabled=enabled),
    )


def _period_text(end: date) -> str:
    return f"{end.year}年{end.month}月期"


# ---- 株価の図 ----


_SELL_LINES: tuple[tuple[SignalKind, LineKind], ...] = (
    (SignalKind.STOP, "stop"),
    (SignalKind.TRAIL, "trail"),
)


def _line_values(
    stored: StoredInstrument, holding: Holding, row: StoredEvaluation
) -> list[RefLine]:
    """横の線（判定の行の日の株数の基準）。買値と、枠の合図の線と、その起点の高値。"""
    lines: list[RefLine] = []
    signals = holding.signals
    if signals is not None and signals.entry_value is not None:
        lines.append(RefLine("買値", Fraction(signals.entry_value), "buy"))
    if stored.segment is Segment.ROTATION:
        sells = [
            RefLine(SIGNAL_KIND_LABEL[kind], Fraction(line), tone)
            for kind, tone in _SELL_LINES
            if (line := evidence_of(row, kind).get("line")) is not None
        ]
        # 先に当たる高いほうだけ（主役のゲージと同じ線。低いほうまで描くと、買値より下に利益保護線が出る）
        lines += [max(sells, key=lambda item: item.value)] if sells else []
    if stored.segment is Segment.MULTIBAGGER:
        line = evidence_of(row, SignalKind.DRAWDOWN).get("line")
        if line is not None:
            lines.append(RefLine("急落線", Fraction(line), "drop"))
    if stored.segment is not Segment.CORE:
        kind = SignalKind.TRAIL if stored.segment is Segment.ROTATION else SignalKind.DRAWDOWN
        high = evidence_of(row, kind).get("high")
        if high is not None:
            lines.append(RefLine("高値", Fraction(high), "high"))
    return lines


def build_detail_chart(
    stored: StoredInstrument,
    holding: Holding,
    row: StoredEvaluation | None,
    bars: tuple[PriceBarInput, ...] | None,
    *,
    period: ChartPeriod,
    earnings_date: date | None,
) -> PriceChartsView:
    """株価の図。図は分割だけ調整した値なので、線は行の日の比率でそろえる。"""
    lines: list[RefLine] = []
    if row is None or not bars or bars[-1].day != row.trade_date or row.close_micros <= 0:
        bars = None
    else:
        factor = bars[-1].close / Fraction(row.close_micros, _MICROS)
        lines = [
            RefLine(line.name, line.value * factor, line.kind)
            for line in _line_values(stored, holding, row)
        ]
    return build_price_charts(
        ticker=stored.ticker,
        period=period,
        bars=bars,
        lines=lines,
        start_date=stored.entry_date,
        earnings_date=earnings_date,
    )


# ---- 判断 ----


def _ask_link(action: Action, prompt_href: str | None, *, asked: bool) -> LinkView | None:
    """合図から AI に聞くリンク。売りの合図には出さない（売るかを AI に聞かせない）。

    株価で決まる見直しの合図は、AI に聞く文に状態が載らないので、合図の名前を入れずに銘柄の読みを聞く。
    """
    if prompt_href is None or action.event.kind in SELL_KINDS:
        return None
    if action.event.kind not in ASKABLE_KINDS:
        return LinkView("この銘柄の AI 解説", prompt_href)
    if asked:
        return LinkView("この合図の解説を読む", "#ai-readings")
    return LinkView("この合図の AI 解説", prompt_href)


def _decision(action: Action, ask: LinkView | None, *, is_hero: bool) -> DecisionView:
    text = action_text(action)
    head = f"{action.ticker}："
    current = _DECISION_TEXT.get(action.event.decision or "")
    is_sold = action.rank is ActionRank.SELL_DECIDED
    return DecisionView(
        name=SIGNAL_KIND_LABEL[action.event.kind],
        is_hero=is_hero,
        what=text.what.removeprefix(head),
        next_step=text.next_step,
        reason=text.reason,
        note=text.note,
        path=f"/holdings/{action.ticker}/signals/{action.event.event_id}/decision",
        is_sold=is_sold,
        current_text=None if current is None else f"いまの判断は「{current}」です",
        ask=ask,
        question=None if is_sold else SIGNAL_QUESTION.get(action.event.kind),
    )


# ---- 良い変化・注意点・前回比 ----


def _improvements(row: StoredEvaluation | None, prev: StoredEvaluation | None) -> tuple[str, ...]:
    if row is None or prev is None:
        return ()
    found = [
        recovered_text(kind)
        for kind, before, state in state_pairs(row, prev)
        if state == "clear" and before == "fired"
    ]
    if row.high_date is not None and prev.high_date is not None and row.high_date > prev.high_date:
        found.append(NEW_HIGH_TEXT)
    return tuple(found)


def _cautions(
    stored: StoredInstrument, holding: Holding, expected_day: date
) -> tuple[CautionView, ...]:
    """出ている合図・確認済みでまだ当たっている合図・判定できていない合図・仮説の未設定。"""
    signals = holding.signals
    if signals is None:
        return ()
    head = f"{stored.ticker}："
    actions = actions_for(holding)
    cautions = [CautionView(action_text(action).what.removeprefix(head)) for action in actions]
    told = {action.event.kind for action in actions}
    cautions += [
        CautionView(f"{SIGNAL_KIND_LABEL[kind]}（確認済み）")
        for kind, shown in signals.states.items()
        if shown.state is ShownState.FIRED and kind not in told
    ]
    for item in build_board((holding,), expected_day=expected_day).undecided:
        text = undecided_text(item, trade_date=signals.trade_date)
        cautions.append(
            CautionView(
                text=text.text.removeprefix(head),
                note=text.note,
            )
        )
    if any(is_unset(kind, shown) for kind, shown in signals.states.items()):
        cautions.append(CautionView(THESIS_LINE))
    return tuple(cautions)


def _changes(
    stored: StoredInstrument,
    row: StoredEvaluation | None,
    prev: StoredEvaluation | None,
    entry_micros: Fraction | None,
    prev_entry_micros: Fraction | None,
    today: date,
) -> ChangesView:
    if row is None or prev is None:
        return ChangesView(message=NO_PREVIOUS_TEXT)
    return ChangesView(
        turn=build_turn(
            row,
            prev,
            stored.segment,
            entry_micros=entry_micros,
            previous_entry_micros=prev_entry_micros,
            today=today,
        ),
        states=tuple(
            f"{SIGNAL_KIND_LABEL[kind]}：{_STATE_WORD.get(before, before)}"
            f" → {_STATE_WORD.get(state, state)}"
            for kind, before, state in state_pairs(row, prev)
            if before != state
        ),
    )


def _next_earnings(
    stored: StoredInstrument, day: date | None, today: date
) -> NextEarningsView | None:
    """入力してある決算日まで。過ぎていれば、まだと同じ（新しい日を入れてもらう）。"""
    if not asks_earnings(stored):
        return None
    if day is None or day < today:
        return NextEarningsView(None, NO_EARNINGS_TEXT)
    return NextEarningsView((day - today).days, fmt.day_label(day, today=today))


# ---- 材料 ----


def material_groups(materials: HoldingMaterials, segment: Segment) -> tuple[MaterialGroupView, ...]:
    """枠ごとのものさし。ETF は株価の材料だけで、core の ETF は無い。"""
    if segment is Segment.CORE:
        return () if materials.is_etf else (
            MaterialGroupView("", dividend_scales(materials.company)),
        )
    price = MaterialGroupView("株価", price_scales(materials.price))
    if materials.is_etf:
        return (price,)
    return price, MaterialGroupView("会社", growth_scales(materials.company, segment))


def _basis_text(materials: HoldingMaterials, today: date) -> str | None:
    """会社の材料がいつの決算のものか。"""
    end, accepted = materials.company.basis_period_end, materials.company.basis_accepted
    if materials.is_etf or end is None or accepted is None:
        return None
    filed = fmt.day_label(to_new_york(accepted).date(), today=today)
    return f"{_period_text(end)}の決算（{filed}に提出）"


# ---- 過去の合図 ----


def _past_signal(event: StoredEvent, today: date) -> PastSignalView:
    decision = _DECISION_TEXT.get(event.decision or "")
    text = "判断なし" if decision is None else f"判断は「{decision}」"
    if decision is not None and event.decided_at is not None:
        # DB は naive UTC
        day = event.decided_at.replace(tzinfo=UTC).astimezone(JST).date()
        text = f"{text}（{fmt.day_label(day, today=today)}）"
    start = fmt.day_label(event.occurred_on, today=today)
    end = event.resolved_on
    return PastSignalView(
        kind_text=SIGNAL_KIND_LABEL[SignalKind(event.kind)],
        span_text=f"{start}から続いています"
        if end is None
        else f"{start} から {fmt.day_label(end, today=today)} まで",
        decision_text=text,
    )


# ---- 全体 ----


def build_detail(
    stored: StoredInstrument,
    holding: Holding,
    *,
    settings: Settings,
    expected_day: date,
    today: date,
    row: StoredEvaluation | None,
    previous: StoredEvaluation | None,
    entry_micros: Fraction | None,
    previous_entry_micros: Fraction | None,
    events: Sequence[StoredEvent],
    materials: HoldingMaterials,
    charts: PriceChartsView,
    trends: FinancialTrendsView,
    ai_readings: AiReadingsView,
    earnings_date: date | None = None,
    sec_through: date | None = None,
    thesis: StoredThesis | None = None,
    thesis_now: ThesisNumbers | None = None,
    thesis_period_end: date | None = None,
    asked_event_ids: frozenset[int] = frozenset(),
    over_since: date | None = None,
) -> DetailView:
    """詳細の表示モデル。`holding` は snapshot の保有、`row`・`previous` は今の回の新しい 2 行。

    `earnings_date` は入力してある決算日（過ぎた日のこともある）。
    `thesis` は今の仮説、`thesis_now`・`thesis_period_end` は今の会社の材料の数字と決算期末。
    `asked_event_ids` は、`ai_readings` に出している読みが触れている合図（`asked_events` に最新の本文だけを渡す）。
    `over_since` は、高値を更新し続けている最初の日（`gauge.over_since`）。
    """
    actions = actions_for(holding)
    shown_ids = {action.event.event_id for action in actions}
    base = f"/holdings/{stored.ticker}"
    core = stored.segment is Segment.CORE
    company = stored.kind is not SecurityKind.ETF and not materials.is_etf
    hero = detail_hero(holding, settings, today=today, over_since=over_since)
    note = None
    if core:
        note = ETF_NO_COMPANY if materials.is_etf else CORE_PRECURSOR_NOTE
    return DetailView(
        ticker=stored.ticker,
        name=stored.name,
        frame=FrameView(
            Tab.STOCKS,
            stored.name,
            back_href="/holdings",
            ticker=stored.ticker,
            end_text=SEGMENT_LABEL[stored.segment],
            ask_href=prompt_href(stored.ticker, is_etf=not company),
            has_hero=True,
        ),
        hero=hero,
        entry_rows=(*detail_entry_rows(holding), ("種類", KIND_TEXT[stored.kind])),
        decisions=tuple(
            _decision(
                action,
                _ask_link(
                    action, ai_readings.prompt_href, asked=action.event.event_id in asked_event_ids
                ),
                is_hero=hero.is_alert and index == 0,
            )
            for index, action in enumerate(actions)
        ),
        decisions_title="ほかの合図" if hero.is_alert else "確認済みの合図",
        sold_path=f"{base}/sold",
        input=input_link(stored, InputFacts(earnings_date, thesis is not None), today=today),
        improvements=_improvements(row, previous),
        no_improvement_text=NONE_TEXT if row and previous else NO_PREVIOUS_TEXT,
        cautions=_cautions(stored, holding, expected_day),
        changes=_changes(stored, row, previous, entry_micros, previous_entry_micros, today),
        next_earnings=_next_earnings(stored, earnings_date, today),
        thesis_rows=thesis_rows(stored),
        charts=charts,
        evidence_day_text=None if row is None else fmt.day_label(row.trade_date, today=today),
        evidence_note=waiting_note(holding, row),
        evidence=build_evidence(
            holding, row, settings, materials, sec_through=sec_through, today=today
        ),
        materials=material_groups(materials, stored.segment),
        materials_basis=_basis_text(materials, today),
        materials_note=note,
        financial_trends=trends,
        ai_readings=ai_readings,
        past_signals=tuple(
            _past_signal(event, today) for event in events if event.id not in shown_ids
        ),
        filings_path=f"{base}/filings" if company else None,
        thesis=_thesis_view(
            stored,
            thesis,
            thesis_now,
            thesis_period_end,
            enabled=settings.thesis_signals_enabled,
        )
        if company
        else None,
    )
