"""銘柄の詳細の「合図」の節: 合図ごとに、線まで どれだけあるかを、ものさしで見せるための値。

数字は、保存した判定の行に残した根拠だけから出す。画面で判定し直さない。
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from fractions import Fraction

from src.analysis.signals import NO_THESIS, SELL_KINDS, THESIS_MARK, SignalKind
from src.domain.labels import SIGNAL_KIND_LABEL
from src.domain.signal_board import THESIS_KINDS, ShownSignal, ShownState, WaitReason
from src.domain.types import Holding, Settings
from src.market.holding_materials import (
    Drawdown,
    Filing,
    HoldingMaterials,
    filings_covered_from,
)
from src.market.sec_daily.filings_8k import item_labels
from src.market.sec_daily.report_documents import index_url
from src.storage.signals_repo import StoredEvaluation
from src.view import format as fmt
from src.view.badge import Status, StatusBadge
from src.view.material_rows import percent_text
from src.view.scale import MISSING, ScaleState, ScaleView, plain, position
from src.view.signal_text import basis_name, rule_text
from src.view.turns import evidence_of

THESIS_OFF_TEXT = "止めています（設定）"
UNWATCHABLE_TEXT = "この会社の基準の値では見張れません"
BELOW_LINE_NOTE = "売る値段は、線より下になることがあります"
FILINGS_MISSING = "取得できていません"
FILINGS_INCOMPLETE = "一覧はまだそろっていません"
FILING_UNKNOWN_ITEMS = "内容は原文で確かめてください"
FILING_NO_ITEMS = "項目なし"
NOT_CHECKED_YET = "1 年ごとの判定の日がまだ来ていません"


@dataclass(frozen=True)
class FilingView:
    date_text: str
    items_text: str
    href: str


@dataclass(frozen=True)
class DrawdownView:
    """急落のときに並べる、同じ期間の S&P 500 と、会社の発表（8-K）。"""

    index_text: str
    filings: tuple[FilingView, ...] = ()
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class SignalEvidenceView:
    """`scales` が 1 つで題と同じ名前なら、ものさし 1 本だけを出す。"""

    title: str
    badge: StatusBadge
    scales: tuple[ScaleView, ...]
    rule: str
    value_text: str  # 判定に使った値（「合図の決まり」の中に出す）
    sentence: str | None = None
    occurred_text: str | None = None
    note: str | None = None
    drawdown: DrawdownView | None = None
    guide_href: str = ""  # 合図の説明（`/signals/{kind}`）

    @property
    def is_single(self) -> bool:
        return len(self.scales) == 1 and self.scales[0].name == self.title


# --- 状態 -------------------------------------------------------------------


def is_unset(kind: SignalKind, shown: ShownSignal) -> bool:
    """仮説が未設定の間の、仮説の合図。"""
    return kind in THESIS_KINDS and shown.missing == NO_THESIS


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


_SCALE_STATE = {ShownState.FIRED: ScaleState.BAD, ShownState.CLEAR: ScaleState.OK}
# 新しい株価を待つ間も、前の判定の値（線まで どれだけか）を曇った管で見せる合図
_LAST_VALUES = (SignalKind.STOP, SignalKind.TRAIL, SignalKind.TIMEOUT, SignalKind.DRAWDOWN)


def waiting_note(holding: Holding, row: StoredEvaluation | None) -> str | None:
    """株価を待っている間の、節の先頭の 1 文。"""
    signals = holding.signals
    if signals is None or row is None:
        return None
    waiting = any(
        shown.state is ShownState.PENDING and shown.reason is WaitReason.FETCHING
        for shown in signals.states.values()
    )
    return "新しい株価を待っています。値は前の判定のものです" if waiting else None


# --- ものさし ----------------------------------------------------------------


def _fraction(text: str | None) -> Fraction | None:
    """保存した根拠の値。無い・数として読めないときは None。"""
    try:
        return None if not text else Fraction(text)
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _number(evidence: Mapping[str, str], key: str) -> Fraction | None:
    return _fraction(evidence.get(key))


def _whole_percent(value: Fraction) -> str:
    sign = fmt.MINUS if value < 0 else ""
    return f"{sign}{abs(round(value * 100))}%"


def _line_scale(title: str, name: str, base_key: str, evidence: Mapping[str, str], state: ScaleState) -> ScaleView:
    """線のある合図。値は起点（買値・高値）からの %、基準は線の %。どちらも同じ行に残した値から出す。"""
    close, line, start = (_number(evidence, key) for key in ("close", "line", base_key))
    if close is None or line is None or start is None or start <= 0 or line >= start:
        return ScaleView(title, MISSING, ScaleState.UNKNOWN, name, is_words=True)
    value, base = close / start - 1, line / start - 1
    low, high = base * 2, -base if base_key == "entry_value" else Fraction(0)
    return ScaleView(
        name=title,
        value=percent_text(value, signed=True),
        state=state,
        note=name,
        at=position(value, low, high),
        base_at=position(base, low, high),
        base_text=f"線 {_whole_percent(base)}",
    )


def _days_scale(title: str, evidence: Mapping[str, str], state: ScaleState, *, rebased: bool) -> ScaleView:
    held, limit = _number(evidence, "held_days"), _number(evidence, "limit")
    name = "枠変更後" if rebased else "保有日数"
    if held is None or limit is None or limit <= 0:
        return ScaleView(title, MISSING, ScaleState.UNKNOWN, name, is_words=True)
    high = limit * Fraction(5, 4)
    zero = Fraction(0)
    return ScaleView(
        name=title,
        value=f"{held} 日",
        state=state,
        note=name,
        at=position(held, zero, high),
        base_at=position(limit, zero, high),
        base_text=f"期限 {limit} 取引日",
    )


def _percent_row(name: str, evidence: Mapping[str, str], key: str, note: str = "", *, signed: bool = True) -> ScaleView:
    value = _number(evidence, key)
    return plain(name, None if value is None else percent_text(value, signed=signed), note=note)


def _was(evidence: Mapping[str, str], key: str, label: str, *, signed: bool) -> str:
    value = _number(evidence, key)
    return "" if value is None else f"{label} {percent_text(value, signed=signed)}"


def _scales(
    kind: SignalKind, shown: ShownSignal, evidence: Mapping[str, str], badge: StatusBadge, *, rebased: bool
) -> tuple[ScaleView, ...]:
    title = SIGNAL_KIND_LABEL[kind]
    state = _SCALE_STATE.get(shown.state, ScaleState.UNKNOWN)
    if shown.state is ShownState.OFF:
        return (ScaleView(title, badge.label, is_words=True),)
    if state is ScaleState.UNKNOWN and (kind not in _LAST_VALUES or not evidence):
        return (ScaleView(title, badge.label, state, is_words=True),)
    match kind:
        case SignalKind.STOP:
            name = "枠変更日比" if rebased else "買値比"
            return (_line_scale(title, name, "entry_value", evidence, state),)
        case SignalKind.TRAIL | SignalKind.DRAWDOWN:
            return (_line_scale(title, "高値比", "high", evidence, state),)
        case SignalKind.TIMEOUT:
            return (_days_scale(title, evidence, state, rebased=rebased),)
        case SignalKind.DIVIDEND_CUT:
            word = "減少" if state is ScaleState.BAD else "減少なし"
            return (ScaleView(title, word, state, "1 株の配当、前年同期比", is_words=True),)
        case SignalKind.GROWTH_WORSE:
            return (
                _percent_row("資産−利益 成長差", evidence, "gap"),
                _percent_row("株式数増減", evidence, "share_change"),
            )
        case SignalKind.VTI_LAG:
            days = [day for day in evidence.get("check_dates", "").split(",") if day]
            diffs = evidence.get("diffs", "").split(",")
            return tuple(
                _percent_row("対 VTI", {"diff": diff}, "diff", _day_text(day))
                for day, diff in zip(days, diffs, strict=False)
            )
    label = "1 つ前" if kind is SignalKind.THESIS_BROKEN else "置いた時"
    before = "revenue_growth_prior" if kind is SignalKind.THESIS_BROKEN else "baseline_revenue_growth"
    rows = [
        _percent_row("売上成長率", evidence, "revenue_growth", _was(evidence, before, label, signed=True)),
        _percent_row(
            "粗利益率",
            evidence,
            "gross_margin",
            _was(evidence, "baseline_gross_margin", "置いた時", signed=False),
            signed=False,
        ),
    ]
    if kind is SignalKind.THESIS_BROKEN:
        rows.append(_percent_row("株式数増減", evidence, "share_change"))
    return tuple(rows)


def _day_text(iso: str) -> str:
    try:
        day = date.fromisoformat(iso)
    except ValueError:
        return iso
    return f"{day.year}年{fmt.month_day(day)}"


# --- 判定に使った値の文 ---------------------------------------------------------


def _money(text: str | None) -> str:
    value = _fraction(text)
    if value is None:
        return "? データ不足"
    return fmt.unit_price(Decimal(value.numerator) / Decimal(value.denominator))


def _ratio_percent(text: str | None, *, signed: bool = True) -> str:
    return percent_text(_fraction(text), signed=signed)


def value_text(kind: SignalKind, evidence: Mapping[str, str], *, rebased: bool) -> str:
    """最新の行に残した値。画面で計算し直さない。"""
    if kind is SignalKind.DIVIDEND_CUT:
        # 判定は公開データの材料。残した値は、別の減配かを見分けるためだけのもの
        return "配当の値は、下の「材料」で確かめます"
    if not evidence:
        return "? データ不足"
    close = _money(evidence.get("close"))
    line = _money(evidence.get("line"))
    match kind:
        case SignalKind.STOP:
            entry = _money(evidence.get("entry_value"))
            return f"終値 {close} ／ {basis_name(rebased)}（その日の株数にそろえた値） {entry} ／ 線 {line}"
        case SignalKind.TRAIL:
            return f"終値 {close} ／ 高値 {_money(evidence.get('high'))} ／ 線 {line}"
        case SignalKind.TIMEOUT:
            held, limit = evidence.get("held_days", "?"), evidence.get("limit", "?")
            name = "枠を変えてからの日数" if rebased else "持った日数"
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
            days = [day for day in evidence.get("check_dates", "").split(",") if day]
            if not days:
                return NOT_CHECKED_YET
            diffs = evidence.get("diffs", "").split(",")
            return " ／ ".join(
                f"{_day_text(day)}の VTI との差 {_ratio_percent(diff)}"
                for day, diff in zip(days, diffs, strict=False)
            )
    return "? データ不足"


def thesis_value_text(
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


# --- 会社の発表（8-K） ----------------------------------------------------------


def _filing_items(items: str | None) -> str:
    if items is None:
        return FILING_UNKNOWN_ITEMS
    return "・".join(item_labels(items)) or FILING_NO_ITEMS


def filing_views(
    cik: int | None, filings: Sequence[Filing], *, today: date
) -> tuple[FilingView, ...]:
    if cik is None:  # CIK が無い会社には 8-K の一覧も無い
        return ()
    return tuple(
        FilingView(
            date_text=fmt.day_label(filing.filed, today=today),
            items_text=_filing_items(filing.items),
            href=index_url(cik, filing.accn),
        )
        for filing in filings
    )


def filing_notes(
    has_filings: bool,
    *,
    filings_from: date | None,
    sec_through: date | None,
    since: date | None,
    today: date,
) -> tuple[str, ...]:
    """8-K の一覧がどこまでそろっているかの知らせ。`since` は一覧の起点の日（None は全部）。"""
    covered = filings_covered_from(filings_from, sec_through)
    if filings_from is None:
        return (FILINGS_INCOMPLETE if has_filings else FILINGS_MISSING,)
    if covered is None or sec_through is None:
        return (FILINGS_MISSING,)
    if since is not None and covered > since:
        return (f"{fmt.short_day(covered, today=today)}より前の分は取得できていません",)
    if has_filings:
        return ()
    after = "" if since is None else f"{fmt.short_day(since, today=today)}より後の "
    return (f"{fmt.short_day(sec_through, today=today)}までの一覧に、{after}8-K はありません",)


def _drawdown_view(
    found: Drawdown, *, is_etf: bool, sec_through: date | None, today: date
) -> DrawdownView:
    change = percent_text(found.spy_change, signed=True)
    since = fmt.month_day(found.high_date)
    index_text = f"同じ期間（{since}の高値から）の S&P 500 は {change}"
    if is_etf:
        return DrawdownView(index_text)
    filings = filing_views(found.cik, found.filings, today=today)
    notes = filing_notes(
        bool(filings),
        filings_from=found.filings_from,
        sec_through=sec_through,
        since=found.high_date,
        today=today,
    )
    return DrawdownView(index_text, filings, notes)


# --- 全体 -------------------------------------------------------------------


def _sentence(kind: SignalKind, shown: ShownSignal, text: str, *, has_scales: bool) -> str | None:
    """ものさしに出せないことを言う 1 文。"""
    if kind in THESIS_KINDS and shown.state is not ShownState.OFF:
        # 待っているもの・見張れない条件は、値の文が言う
        return text if shown.state not in _SCALE_STATE else None
    if kind is SignalKind.VTI_LAG and not has_scales:
        return NOT_CHECKED_YET
    return None


def build_evidence(
    holding: Holding,
    row: StoredEvaluation | None,
    settings: Settings,
    materials: HoldingMaterials,
    *,
    sec_through: date | None,
    today: date,
) -> tuple[SignalEvidenceView, ...]:
    signals = holding.signals
    if signals is None:
        return ()
    found: list[SignalEvidenceView] = []
    for kind in SignalKind:
        shown = signals.states.get(kind)
        # 仮説が未設定の間は出さず、注意点の 1 行にする
        if shown is None or is_unset(kind, shown):
            continue
        # open_events は新しい順
        event = next(
            (e for e in signals.open_events if e.kind is kind and e.resolved_on is None), None
        )
        drawdown = None
        if kind is SignalKind.DRAWDOWN and materials.drawdown is not None:
            drawdown = _drawdown_view(
                materials.drawdown, is_etf=materials.is_etf, sec_through=sec_through, today=today
            )
        values = evidence_of(row, kind)
        if kind in THESIS_KINDS:
            signal = None if row is None else row.signals.get(kind.value)
            missing = str(signal.get("missing", "")) if isinstance(signal, dict) else ""
            if "waiting" in shown.evidence:  # 行が前の仮説のものでも、今の仮説の待ちを出す
                values = shown.evidence
            text = thesis_value_text(kind, shown.state, values, missing)
        else:
            text = value_text(kind, values, rebased=signals.rebased)
        badge = _state_badge(shown)
        scales = _scales(kind, shown, values, badge, rebased=signals.rebased)
        found.append(
            SignalEvidenceView(
                title=SIGNAL_KIND_LABEL[kind],
                badge=badge,
                scales=scales,
                rule=rule_text(kind, settings, rebased=signals.rebased),
                value_text=text,
                sentence=_sentence(kind, shown, text, has_scales=bool(scales)),
                occurred_text=None
                if event is None
                else f"{fmt.day_label(event.occurred_on, today=today)}に出た合図です",
                note=BELOW_LINE_NOTE if kind in SELL_KINDS else None,
                drawdown=drawdown,
                guide_href=f"/signals/{kind.value}",
            )
        )
    return tuple(found)
