"""銘柄の詳細 `/holdings/{ticker}` の組み立て（作り直し② B 部 Task 11）。

節の順は `CLAUDE.md` の表示順（30 秒要約 → 良い変化 → 注意点 → 前回からの変化 → 次に確認すること →
根拠 → AI の意見 → 過去の合図と判断）。状態・値・文・並びの順はここで決め、テンプレートは並べるだけにする。
DB もテンプレートも触らない（読むのは `src/routes/holdings.py`）。
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date
from decimal import Decimal
from fractions import Fraction

from src.analysis.segments import Segment
from src.analysis.signals import (
    NO_THESIS,
    SELL_KINDS,
    THESIS_MARK,
    SignalKind,
    thesis_broken,
    thesis_stalled,
)
from src.analysis.thesis_checks import ThesisNumbers, quarters_since
from src.charts.period import ChartPeriod
from src.charts.types import PriceBarInput
from src.domain.clock import JST
from src.domain.labels import SEGMENT_LABEL, SIGNAL_KIND_LABEL
from src.domain.overall_status import overall_status
from src.domain.signal_board import (
    ASKABLE_KINDS,
    THESIS_KINDS,
    Action,
    ShownSignal,
    ShownState,
    WaitReason,
    actions_for,
    build_board,
)
from src.domain.types import Holding, SecurityKind, Settings
from src.market.holding_materials import (
    Drawdown,
    Filing,
    HoldingMaterials,
    filings_covered_from,
)
from src.market.sec_daily.filings_8k import item_labels
from src.market.sec_daily.report_documents import index_url
from src.storage.instruments_repo import StoredInstrument
from src.storage.signals_repo import StoredEvaluation, StoredEvent
from src.storage.theses_repo import StoredThesis
from src.view import format as fmt
from src.view.ai_readings import AiReadingsView
from src.view.badge import Status, StatusBadge
from src.view.earnings_form import EarningsFormView
from src.view.entry_values import detail_entry_rows, pct_from_entry_value
from src.view.financial_trends import FinancialTrendsView
from src.view.material_rows import (
    CORE_PRECURSOR_NOTE,
    ETF_NO_COMPANY,
    MaterialRow,
    basis_text,
    material_rows,
    percent_text,
)
from src.view.nav import build_nav
from src.view.price_charts import PriceChartsView, build_price_charts
from src.view.sections import LinkView, NavItem, RowValueView
from src.view.signal_text import (
    action_badge,
    action_text,
    basis_name,
    recovered_text,
    rule_text,
    undecided_text,
)
from src.view.thesis_lines import WatchLine, break_lines, confirm_lines
from src.view.thesis_section import THESIS_EMPTY_TEXT, thesis_rows

KIND_TEXT = {
    SecurityKind.STOCK: "個別株",
    SecurityKind.ETF: "ETF",
}

NONE_TEXT = "ありません"
NO_ACTION_TEXT = "出している合図はありません"
NEW_HIGH_TEXT = "買ってからの高値を更新しました"
NO_PREVIOUS_TEXT = "前の判定がまだありません"
NO_STATE_CHANGE_TEXT = "状態が変わった合図はありません"
THESIS_LINE = "仮説の崩れ・仮説の停滞：仮説が未設定です"
THESIS_OFF_TEXT = "止めています（設定）"
UNWATCHABLE_TEXT = "この会社の基準の値では見張れません"
THESIS_UNSET_TEXT = "仮説が未設定です"
THESIS_BEFORE_SWITCH_TEXT = "育成戦略へ付け替える前に、仮説を作れます"
CANDIDATE_THESIS_TEXT = "候補の時の仮説があります。育成戦略へ付け替えるときに使えます"
BELOW_LINE_NOTE = "売る値段は、線より下になることがあります"
FILINGS_MISSING = "取得できていません"
FILINGS_INCOMPLETE = "一覧はまだそろっていません"
FILING_UNKNOWN_ITEMS = "内容は原文で確かめてください"
FILING_NO_ITEMS = "項目なし"

_MICROS = 1_000_000
_STATE_WORD = {
    "fired": "合図あり",
    "clear": "合図なし",
    "unknown": "判定できない",
    "waiting": "判定待ち",  # 仮説の合図が決算を待っている行（保存した状態は unknown）
}
_DECISION_TEXT = {"keep": "確認した・持ち続ける", "sell": "売ることにした"}


@dataclass(frozen=True)
class SummaryActionView:
    badge: StatusBadge
    what: str
    next_step: str
    reason: str
    note: str | None
    decision_heading: str
    decision_path: str
    ask: LinkView | None = None  # AI に聞く画面か、もう聞いた読みへのリンク


@dataclass(frozen=True)
class CautionView:
    text: str
    note: str | None = None
    edit_path: str | None = None
    thesis_path: str | None = None  # 「仮説を作る」の行き先


@dataclass(frozen=True)
class ThesisView:
    """仮説の節（育成戦略）か、仮説の画面へのリンクだけ（乗換戦略。`section` が偽）。"""

    section: bool
    path: str
    link_text: str
    note: str | None = None
    what_grows: str | None = None  # None は未設定
    basis_text: str = ""
    lines: tuple[WatchLine, ...] = ()
    wait_text: str | None = None


@dataclass(frozen=True)
class ChangesView:
    message: str | None = None  # 前の行が無いとき
    previous_day: str = ""
    pct_before: RowValueView | None = None
    pct_now: RowValueView | None = None
    states: tuple[str, ...] = ()


@dataclass(frozen=True)
class FilingView:
    date_text: str
    items_text: str
    href: str


@dataclass(frozen=True)
class DrawdownView:
    spy_text: str
    filings: tuple[FilingView, ...] = ()
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class SignalEvidenceView:
    title: str
    badge: StatusBadge
    rule: str
    value_text: str
    occurred_text: str | None = None
    note: str | None = None
    drawdown: DrawdownView | None = None
    guide_href: str = ""  # 合図の説明（`/signals/{kind}`）


@dataclass(frozen=True)
class PastSignalView:
    kind_text: str
    occurred_text: str
    resolved_text: str
    decision_text: str


@dataclass(frozen=True)
class UndoSegmentView:
    action: str
    position_no: int
    changed_on: str


@dataclass(frozen=True)
class DetailView:
    ticker: str
    name: str
    nav: tuple[NavItem, ...]
    kind_text: str
    segment_text: str
    entry_rows: tuple[tuple[str, RowValueView], ...]
    overall: StatusBadge
    actions: tuple[SummaryActionView, ...]
    no_action_text: str | None
    sold_path: str
    segment_path: str | None
    undo_segment: UndoSegmentView | None
    improvements: tuple[str, ...]
    no_improvement_text: str  # 良い変化が空のときの文（「無い」と「まだ比べられない」を分ける）
    cautions: tuple[CautionView, ...]
    changes: ChangesView
    earnings_form: EarningsFormView | None
    thesis_rows: tuple[tuple[str, str], ...]
    thesis_empty_text: str | None
    charts: PriceChartsView
    evidence_day_text: str | None
    evidence: tuple[SignalEvidenceView, ...]
    materials: tuple[MaterialRow, ...]
    materials_basis: str | None
    materials_etf_text: str | None
    materials_note: str | None
    financial_trends: FinancialTrendsView
    ai_readings: AiReadingsView
    past_signals: tuple[PastSignalView, ...]
    filings_path: str | None = None  # 「資料を読む」の行き先（個別株だけ）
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
    has_candidate_thesis: bool,
) -> ThesisView | None:
    path = f"/holdings/{stored.ticker}/thesis"
    if stored.segment is Segment.ROTATION:
        if thesis is not None:
            return ThesisView(False, path, "仮説を見る ▸")
        if has_candidate_thesis:
            return ThesisView(False, path, "仮説を見る ▸", note=CANDIDATE_THESIS_TEXT)
        return ThesisView(False, path, "仮説を作る ▸", note=THESIS_BEFORE_SWITCH_TEXT)
    if stored.segment is not Segment.MULTIBAGGER:
        return None
    if thesis is None:
        return ThesisView(True, path, "仮説を作る ▸", note=THESIS_UNSET_TEXT)
    return ThesisView(
        True,
        path,
        "作り直す ▸",
        what_grows=thesis.what_grows,
        basis_text=f"基準の決算期末：{fmt.ymd(thesis.basis_period_end)}",
        lines=(
            *confirm_lines(thesis.baseline, now, values=thesis.values),
            *break_lines(thesis.baseline, now, values=thesis.values),
        ),
        wait_text=_wait_text(thesis, now, period_end, enabled=enabled),
    )


# ---- チャート ----


def _line_values(
    stored: StoredInstrument, holding: Holding, row: StoredEvaluation
) -> list[tuple[str, Fraction]]:
    """横の線（判定の行の日の株数の基準）。"""
    lines: list[tuple[str, Fraction]] = []
    signals = holding.signals
    if signals is not None and signals.entry_value is not None:
        lines.append(("買値の線", Fraction(signals.entry_value)))
    if stored.segment is Segment.ROTATION:
        for kind in (SignalKind.STOP, SignalKind.TRAIL):
            line = _evidence_of(row, kind).get("line")
            if line is not None:
                lines.append((SIGNAL_KIND_LABEL[kind], Fraction(line)))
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
    """株価のチャート。チャートは分割だけ調整した値なので、線は行の日の比率でそろえる。"""
    lines: list[tuple[str, Fraction]] = []
    if row is None or not bars or bars[-1].day != row.trade_date or row.close_micros <= 0:
        bars = None
    else:
        factor = bars[-1].close / Fraction(row.close_micros, _MICROS)
        lines = [(label, value * factor) for label, value in _line_values(stored, holding, row)]
    return build_price_charts(
        ticker=stored.ticker,
        period=period,
        bars=bars,
        lines=lines,
        start_date=stored.entry_date,
        earnings_date=earnings_date,
    )


# ---- 30 秒要約 ----


def _ask_link(action: Action, prompt_href: str | None, *, asked: bool) -> LinkView | None:
    """合図の行から AI に聞くリンク。売りの合図には出さない（売るかを AI に聞かせない。設計 J3）。

    株価で決まる見直しの合図は、本文に状態が載らないので、合図の名前を入れずに銘柄の読みを聞く。
    """
    if prompt_href is None or action.event.kind in SELL_KINDS:
        return None
    if action.event.kind not in ASKABLE_KINDS:
        return LinkView("この銘柄の読みを AI に聞く ▸", prompt_href)
    if asked:
        return LinkView("この合図についての AI の読み ▾", "#ai-readings")
    return LinkView("この合図について AI に聞く ▸", prompt_href)


def _summary_action(action: Action, ask: LinkView | None) -> SummaryActionView:
    text = action_text(action)
    return SummaryActionView(
        badge=action_badge(action),
        what=text.what,
        next_step=text.next_step,
        reason=text.reason,
        note=text.note,
        decision_heading="判断を入れる" if action.event.decision is None else "判断を入れ直す",
        decision_path=f"/holdings/{action.ticker}/signals/{action.event.event_id}/decision",
        ask=ask,
    )


# ---- 良い変化・注意点・前回からの変化 ----


def _evidence_of(row: StoredEvaluation | None, kind: SignalKind) -> Mapping[str, str]:
    signal = None if row is None else row.signals.get(kind.value)
    return signal.get("evidence", {}) if isinstance(signal, dict) else {}


def _row_states(row: StoredEvaluation) -> dict[SignalKind, str]:
    """行に保存した種別ごとの状態。"""
    return {
        kind: "waiting" if "waiting" in signal.get("evidence", {}) else str(signal["state"])
        for kind in SignalKind
        if isinstance(signal := row.signals.get(kind.value), dict)
    }


def _state_pairs(
    row: StoredEvaluation, prev: StoredEvaluation
) -> tuple[tuple[SignalKind, str, str], ...]:
    """比べられる種別の（種別, 前の状態, 今の状態）。仮説が違う判定（作り直した・新しく採った）は比べない。"""
    before = _row_states(prev)
    return tuple(
        (kind, before[kind], state)
        for kind, state in _row_states(row).items()
        if kind in before
        and (
            kind not in THESIS_KINDS
            or _evidence_of(row, kind).get(THESIS_MARK) == _evidence_of(prev, kind).get(THESIS_MARK)
        )
    )


def _improvements(row: StoredEvaluation | None, prev: StoredEvaluation | None) -> tuple[str, ...]:
    if row is None or prev is None:
        return ()
    found = [
        recovered_text(kind)
        for kind, before, state in _state_pairs(row, prev)
        if state == "clear" and before == "fired"
    ]
    if row.high_date is not None and prev.high_date is not None and row.high_date > prev.high_date:
        found.append(NEW_HIGH_TEXT)
    return tuple(found)


def _is_unset(kind: SignalKind, shown: ShownSignal) -> bool:
    return kind in THESIS_KINDS and shown.missing == NO_THESIS


def _cautions(
    stored: StoredInstrument, holding: Holding, expected_day: date
) -> tuple[CautionView, ...]:
    signals = holding.signals
    if signals is None:
        return ()
    cautions: list[CautionView] = []
    for item in build_board((holding,), expected_day=expected_day).undecided:
        text = undecided_text(item, trade_date=signals.trade_date)
        cautions.append(
            CautionView(
                text=text.text,
                note=text.note,
                edit_path=f"/settings/instruments/{stored.id}/edit" if text.needs_edit else None,
            )
        )
    if any(_is_unset(kind, shown) for kind, shown in signals.states.items()):
        cautions.append(CautionView(THESIS_LINE, thesis_path=f"/holdings/{stored.ticker}/thesis"))
    return tuple(cautions)


def _pct_of(holding: Holding, row: StoredEvaluation, entry_micros: Fraction | None) -> RowValueView:
    """その行の日の「買値から」。書き方は一覧と同じ関数を通す。"""
    assert holding.signals is not None  # 詳細は snapshot の保有から組む
    entry = None
    if entry_micros is not None:
        entry = Decimal(entry_micros.numerator) / Decimal(entry_micros.denominator) / _MICROS
    signals = replace(holding.signals, close=Decimal(row.close_micros) / _MICROS, entry_value=entry)
    return pct_from_entry_value(replace(holding, signals=signals))


def _changes(
    holding: Holding,
    row: StoredEvaluation | None,
    prev: StoredEvaluation | None,
    entry_micros: Fraction | None,
    prev_entry_micros: Fraction | None,
) -> ChangesView:
    if row is None or prev is None:
        return ChangesView(message=NO_PREVIOUS_TEXT)
    states = tuple(
        f"{SIGNAL_KIND_LABEL[kind]}：{_STATE_WORD.get(before, before)}"
        f" → {_STATE_WORD.get(state, state)}"
        for kind, before, state in _state_pairs(row, prev)
        if before != state
    )
    return ChangesView(
        previous_day=fmt.ymd(prev.trade_date),
        pct_before=_pct_of(holding, prev, prev_entry_micros),
        pct_now=_pct_of(holding, row, entry_micros),
        states=states or (NO_STATE_CHANGE_TEXT,),
    )


# ---- 根拠 ----


def _state_badge(shown: ShownSignal) -> StatusBadge:
    match shown.state:
        case ShownState.FIRED:
            return StatusBadge(Status.CAUTION, "合図あり")
        case ShownState.CLEAR:
            return StatusBadge(Status.UNCHANGED, "合図なし")
        case ShownState.OFF:
            return StatusBadge(Status.UNCHANGED, "止めています")
        case ShownState.PENDING:
            waits = "決算待ち" if shown.reason is WaitReason.NEXT_REPORT else "株価待ち"
            return StatusBadge(Status.MISSING, f"判定待ち（{waits}）")
    return StatusBadge(Status.MISSING, "判定できない")


def _money(text: str | None) -> str:
    return "? データ不足" if text is None else fmt.unit_price(Decimal(text))


def _ratio_percent(text: str | None, *, signed: bool = True) -> str:
    return percent_text(None if not text else Fraction(text), signed=signed)


def _value_text(kind: SignalKind, evidence: Mapping[str, str], *, rebased: bool) -> str:
    """最新の行に残した値。画面で計算し直さない。"""
    if kind is SignalKind.DIVIDEND_CUT:
        # 判定は公開データの材料。残した値は、別の減配かを見分けるためだけのもの
        return "配当の値は、下の材料の表で確かめます"
    if not evidence:
        return "? データ不足"
    close = _money(evidence.get("close"))
    line = _money(evidence.get("line"))
    match kind:
        case SignalKind.STOP:
            entry = _money(evidence.get("entry_value"))
            name = basis_name(rebased)
            return f"終値 {close} ／ {name}（その日の株数にそろえた値） {entry} ／ 線 {line}"
        case SignalKind.TRAIL:
            return f"終値 {close} ／ 高値 {_money(evidence.get('high'))} ／ 線 {line}"
        case SignalKind.TIMEOUT:
            held, limit = evidence.get("held_days", "?"), evidence.get("limit", "?")
            name = "付け替えてからの日数" if rebased else "持った日数"
            return f"{name} {held} 取引日 ／ 期限 {limit} 取引日"
        case SignalKind.DRAWDOWN:
            high = _money(evidence.get("high"))
            level = _ratio_percent(evidence.get("level"))
            return f"終値 {close} ／ 高値 {high} ／ 線 {line}（高値から {level}）"
        case SignalKind.GROWTH_WORSE:
            gap = _ratio_percent(evidence.get("gap"))
            share = _ratio_percent(evidence.get("share_change"))
            return f"資産と利益の伸びの差 {gap} ／ 株式数の増減 {share}"
        case SignalKind.VTI_LAG:
            days = [d for d in evidence.get("check_dates", "").split(",") if d]
            if not days:
                return "1 年ごとの判定の日がまだ来ていません"
            diffs = evidence.get("diffs", "").split(",")
            return " ／ ".join(
                f"{day} の VTI との差 {_ratio_percent(diff)}"
                for day, diff in zip(days, diffs, strict=False)
            )
    return "? データ不足"


def _thesis_value_text(
    kind: SignalKind, state: ShownState, evidence: Mapping[str, str], missing: str
) -> str:
    """仮説の合図の値。最新の行に残した値を並べる。"""
    if state is ShownState.OFF:
        return THESIS_OFF_TEXT
    match evidence.get("waiting"):
        case "next":
            return "次の決算を待っています"
        case "fourth":
            return f"4 つ目の決算を待っています（今は {evidence.get('reports', '?')} つ目）"
    if not set(evidence) - {THESIS_MARK, "unwatchable"}:
        return f"{UNWATCHABLE_TEXT}（{missing}）" if "unwatchable" in evidence else "? データ不足"
    others = "は満たしています" if kind is SignalKind.THESIS_STALLED else "には当たっていません"
    rest = f" ／ 見張れない条件: {missing}（ほかの条件{others}）" if "unwatchable" in evidence else ""
    growth = _ratio_percent(evidence.get("revenue_growth"))
    margin = _ratio_percent(evidence.get("gross_margin"), signed=False)
    base_margin = _ratio_percent(evidence.get("baseline_gross_margin"), signed=False)
    margins = f"粗利益率 {margin}（置いた時 {base_margin}）"
    if kind is SignalKind.THESIS_STALLED:
        base_growth = _ratio_percent(evidence.get("baseline_revenue_growth"))
        return f"売上の伸び {growth}（置いた時 {base_growth}） ／ {margins}{rest}"
    prior = _ratio_percent(evidence.get("revenue_growth_prior"))
    share = _ratio_percent(evidence.get("share_change"))
    return f"売上の伸び {growth}（1 つ前 {prior}） ／ {margins} ／ 株式数の増減 {share}{rest}"


def _filing_items(items: str | None) -> str:
    if items is None:
        return FILING_UNKNOWN_ITEMS
    return "・".join(item_labels(items)) or FILING_NO_ITEMS


def filing_views(cik: int | None, filings: Sequence[Filing]) -> tuple[FilingView, ...]:
    if cik is None:  # CIK が無い会社には 8-K の一覧も無い
        return ()
    return tuple(
        FilingView(
            date_text=fmt.ymd(filing.filed),
            items_text=_filing_items(filing.items),
            href=index_url(cik, filing.accn),
        )
        for filing in filings
    )


def filing_notes(
    has_filings: bool, *, filings_from: date | None, sec_through: date | None, since: date | None
) -> tuple[str, ...]:
    """8-K の一覧がどこまでそろっているかの知らせ。`since` は一覧の起点の日（None は全部）。"""
    covered = filings_covered_from(filings_from, sec_through)
    if filings_from is None:
        return (FILINGS_INCOMPLETE if has_filings else FILINGS_MISSING,)
    if covered is None or sec_through is None:
        return (FILINGS_MISSING,)
    if since is not None and covered > since:
        return (f"{fmt.ymd(covered)} より前の分は取得できていません",)
    if has_filings:
        return ()
    after = "" if since is None else f"{fmt.ymd(since)} より後の "
    return (f"{fmt.ymd(sec_through)} までの一覧に、{after}8-K はありません",)


def _drawdown_view(found: Drawdown, *, is_etf: bool, sec_through: date | None) -> DrawdownView:
    """急落のときに並べる、同じ期間の SPY と、高値の日より後の 8-K。"""
    spy = percent_text(found.spy_change, signed=True)
    spy_text = f"同じ期間（{fmt.ymd(found.high_date)} から {fmt.ymd(found.trade_date)}）の SPY：{spy}"
    if is_etf:
        return DrawdownView(spy_text)
    filings = filing_views(found.cik, found.filings)
    notes = filing_notes(
        bool(filings), filings_from=found.filings_from, sec_through=sec_through, since=found.high_date
    )
    return DrawdownView(spy_text, filings, notes)


def _evidence(
    holding: Holding,
    row: StoredEvaluation | None,
    settings: Settings,
    materials: HoldingMaterials,
    sec_through: date | None,
) -> tuple[SignalEvidenceView, ...]:
    signals = holding.signals
    if signals is None:
        return ()
    found: list[SignalEvidenceView] = []
    for kind in SignalKind:
        shown = signals.states.get(kind)
        # 仮説が未設定の間は根拠に出さず、注意点の 1 行（`THESIS_LINE`）にする
        if shown is None or _is_unset(kind, shown):
            continue
        # open_events は新しい順
        event = next(
            (e for e in signals.open_events if e.kind is kind and e.resolved_on is None), None
        )
        drawdown = None
        if kind is SignalKind.DRAWDOWN and materials.drawdown is not None:
            drawdown = _drawdown_view(
                materials.drawdown, is_etf=materials.is_etf, sec_through=sec_through
            )
        values = _evidence_of(row, kind)
        if kind in THESIS_KINDS:
            signal = None if row is None else row.signals.get(kind.value)
            missing = str(signal.get("missing", "")) if isinstance(signal, dict) else ""
            if "waiting" in shown.evidence:  # 行が前の仮説のものでも、今の仮説の待ちを出す
                values = shown.evidence
            value_text = _thesis_value_text(kind, shown.state, values, missing)
        else:
            value_text = _value_text(kind, values, rebased=signals.rebased)
        found.append(
            SignalEvidenceView(
                title=SIGNAL_KIND_LABEL[kind],
                badge=_state_badge(shown),
                rule=rule_text(kind, settings, rebased=signals.rebased),
                value_text=value_text,
                occurred_text=None if event is None else f"発生日 {fmt.ymd(event.occurred_on)}",
                note=BELOW_LINE_NOTE if kind in SELL_KINDS else None,
                drawdown=drawdown,
                guide_href=f"/signals/{kind.value}",
            )
        )
    return tuple(found)


# ---- 過去の合図 ----


def _past_signal(event: StoredEvent) -> PastSignalView:
    resolved = event.resolved_on
    decision = _DECISION_TEXT.get(event.decision or "", "判断なし")
    if event.decision is not None and event.decided_at is not None:
        # DB は naive UTC
        day = event.decided_at.replace(tzinfo=UTC).astimezone(JST).date()
        decision = f"{decision}（{fmt.ymd(day)}）"
    return PastSignalView(
        kind_text=SIGNAL_KIND_LABEL[SignalKind(event.kind)],
        occurred_text=f"発生日 {fmt.ymd(event.occurred_on)}",
        resolved_text="続いています" if resolved is None else f"終わった日 {fmt.ymd(resolved)}",
        decision_text=decision,
    )


# ---- 全体 ----


def build_detail(
    stored: StoredInstrument,
    holding: Holding,
    *,
    settings: Settings,
    expected_day: date,
    current_path: str,
    row: StoredEvaluation | None,
    previous: StoredEvaluation | None,
    entry_micros: Fraction | None,
    previous_entry_micros: Fraction | None,
    events: Sequence[StoredEvent],
    materials: HoldingMaterials,
    charts: PriceChartsView,
    trends: FinancialTrendsView,
    ai_readings: AiReadingsView,
    earnings_form: EarningsFormView | None = None,
    undo_changed_on: date | None = None,
    sec_through: date | None = None,
    thesis: StoredThesis | None = None,
    thesis_now: ThesisNumbers | None = None,
    thesis_period_end: date | None = None,
    has_candidate_thesis: bool = False,
    asked_event_ids: frozenset[int] = frozenset(),
) -> DetailView:
    """詳細の表示モデル。`holding` は snapshot の保有、`row`・`previous` は今の回の新しい 2 行。

    `undo_changed_on` は、取り消せる付け替えがあるときの、その付け替えの日。
    `thesis` は今の仮説、`thesis_now`・`thesis_period_end` は今の会社の材料の数字と決算期末。
    `has_candidate_thesis` は、今の仮説が無く、候補の時の仮説だけがあるとき。
    `asked_event_ids` は、`ai_readings` に出している読みが触れている合図（`asked_events` に最新の本文だけを渡す）。
    """
    actions = actions_for(holding)
    shown_ids = {action.event.event_id for action in actions}
    rows = thesis_rows(stored)
    base = f"/holdings/{stored.ticker}"
    core = stored.segment is Segment.CORE
    etf_core = core and materials.is_etf
    company = stored.kind is not SecurityKind.ETF and not materials.is_etf
    return DetailView(
        ticker=stored.ticker,
        name=stored.name,
        nav=build_nav(current_path),
        kind_text=KIND_TEXT[stored.kind],
        segment_text=SEGMENT_LABEL[stored.segment],
        entry_rows=detail_entry_rows(holding),
        overall=overall_status(holding),
        actions=tuple(
            _summary_action(
                action,
                _ask_link(
                    action, ai_readings.prompt_href, asked=action.event.event_id in asked_event_ids
                ),
            )
            for action in actions
        ),
        no_action_text=None if actions else NO_ACTION_TEXT,
        sold_path=f"{base}/sold",
        segment_path=None if core else f"{base}/segment",
        undo_segment=None
        if undo_changed_on is None
        else UndoSegmentView(
            f"{base}/segment/undo", stored.position_no, undo_changed_on.isoformat()
        ),
        improvements=_improvements(row, previous),
        no_improvement_text=NONE_TEXT if row and previous else NO_PREVIOUS_TEXT,
        cautions=_cautions(stored, holding, expected_day),
        changes=_changes(holding, row, previous, entry_micros, previous_entry_micros),
        earnings_form=earnings_form,
        thesis_rows=rows,
        thesis_empty_text=None if rows else THESIS_EMPTY_TEXT,
        charts=charts,
        evidence_day_text=None if row is None else f"{fmt.ymd(row.trade_date)} の判定の値",
        evidence=_evidence(holding, row, settings, materials, sec_through),
        materials=material_rows(materials, stored.segment),
        materials_basis=basis_text(materials),
        materials_etf_text=ETF_NO_COMPANY if etf_core else None,
        materials_note=CORE_PRECURSOR_NOTE if core and not materials.is_etf else None,
        financial_trends=trends,
        ai_readings=ai_readings,
        past_signals=tuple(
            _past_signal(event) for event in events if event.id not in shown_ids
        ),
        filings_path=f"{base}/filings" if company else None,
        thesis=_thesis_view(
            stored,
            thesis,
            thesis_now,
            thesis_period_end,
            enabled=settings.thesis_signals_enabled,
            has_candidate_thesis=has_candidate_thesis,
        )
        if company
        else None,
    )
