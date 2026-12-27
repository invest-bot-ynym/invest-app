"""記録の画面の表示用データを組み立てる。
仕様 docs/specs/2026-07-31-history-screen-design.md、形は docs/design/2026-12-25-p4-parts.md の 3-7。

文字列化はここだけ。テンプレートは描くだけにする。
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date
from urllib.parse import urlencode

from src.ai.services import AI_SERVICES
from src.domain.clock import JST, today_jst
from src.domain.gauge import Cell
from src.domain.history import AnalysisRecord, HistorySnapshot, resolve_history_state
from src.domain.list_state import ListState
from src.view import format as fmt
from src.view.hero import HeroLine, HeroView, count_gauge
from src.view.nav import FrameView, Tab
from src.view.sections import ErrorCardView, LinkChipView

PATH = "/history"
ALL_TICKER = "all"
PICK_CHIPS = 4  # これより多い絞り込みは、横に送る列にする

EMPTY_TEXT = "答えを保存すると、ここに日付順で並びます"
FILTERED_EMPTY_TEXT = "この銘柄の記録はまだありません"
NO_READING = "AI 解説はまだありません"
PERFORMANCE_LINE = "売買ごとの結果と、VTI との比較"

# 知らない種類は、値をそのまま出す（後の版で足した種類の行があっても、画面を止めない）
_KIND_LABEL = {
    "holding": "保有銘柄",
    "candidate": "候補",
    "compare": "比較",
    "thesis": "仮説",
    "regular": "前の書式",
}

UNREADABLE_TEXT = "? 読み取れませんでした（原文を見てください）"


@dataclass(frozen=True)
class HistoryAnswerView:
    """開いた中身の 1 社ぶん。"""

    ai_label: str
    gist_text: str
    raw_text: str


@dataclass(frozen=True)
class LampView:
    """社の灯 1 つ。色だけにしないために、答えが無い・読めないは語で添える。"""

    name: str
    cell: str  # clear（答えあり）・off（まだ）・wait（読み取れない）
    note: str


@dataclass(frozen=True)
class HistoryRowView:
    """`lines` は閉じたままで見える行（見比べと前回からの変化。前の書式では社ごとの見立ての 1 語）。"""

    row_id: str
    ticker: str
    name: str
    date_text: str
    kind_text: str
    lines: tuple[str, ...]
    lamps: tuple[LampView, ...]
    answers: tuple[HistoryAnswerView, ...]
    source_text: str


@dataclass(frozen=True)
class HistoryView:
    state: ListState
    frame: FrameView
    is_sample: bool
    # テンプレートに基本状態の分岐をさせない
    show_skeleton: bool = False
    hero: HeroView | None = None
    performance_line: str = PERFORMANCE_LINE
    ticker_chips: tuple[LinkChipView, ...] = ()
    many_chips: bool = False
    count_text: str | None = None
    empty_text: str | None = None
    filtered_empty_text: str | None = None
    rows: tuple[HistoryRowView, ...] = ()
    old_rows: tuple[HistoryRowView, ...] = ()
    old_title: str = ""
    old_open: bool = False  # 前の書式しか無いときは、開いた形で出す
    error: ErrorCardView | None = None


def _sorted_records(snapshot: HistorySnapshot) -> tuple[AnalysisRecord, ...]:
    return tuple(sorted(snapshot.records, key=lambda r: r.analyzed_on, reverse=True))


def history_tickers(snapshot: HistorySnapshot) -> tuple[str, ...]:
    """チップに出すティッカー。新しい分析が先の登場順・重複除去。
    ルートの 404 判定（未知の ticker）にも使う。"""
    seen: list[str] = []
    for record in _sorted_records(snapshot):
        if record.ticker not in seen:
            seen.append(record.ticker)
    return tuple(seen)


def _normalized(query: Mapping[str, str], ticker: str) -> dict[str, str]:
    """チップのリンクに引き継ぐパラメータ。知らないものは落とす（仕様 4章）。"""
    params = {"ticker": ticker}
    scenario = query.get("scenario")
    if scenario:
        params["scenario"] = scenario
    return params


def _chip_href(params: Mapping[str, str], value: str) -> str:
    return f"{PATH}?{urlencode({**params, 'ticker': value})}"


def _chips(
    params: Mapping[str, str], ticker: str, tickers: tuple[str, ...]
) -> tuple[LinkChipView, ...]:
    """銘柄の絞り込み。選べる銘柄が 1 つ以下なら出さない（絞り込んでいるときは、戻れるように出す）。"""
    if len(tickers) < 2 and ticker == ALL_TICKER:
        return ()
    options = ((ALL_TICKER, "すべて"), *((t, t) for t in tickers))
    return tuple(
        LinkChipView(
            label=label,
            href=_chip_href(params, value),
            is_current=value == ticker,
        )
        for value, label in options
    )


def _lines(record: AnalysisRecord) -> tuple[str, ...]:
    if record.is_old_form:
        return (" ／ ".join(f"{a.ai_label} {a.old_evaluation}" for a in record.answers),)
    return (record.headline or UNREADABLE_TEXT, *record.changes)


def _answers(record: AnalysisRecord) -> tuple[HistoryAnswerView, ...]:
    return tuple(
        HistoryAnswerView(answer.ai_label, answer.gist or UNREADABLE_TEXT, answer.raw_text)
        for answer in record.answers
    )


def _lamps(record: AnalysisRecord) -> tuple[LampView, ...]:
    """3 社の灯。貼っていない社は消えた灯。"""
    found = {answer.ai_label: answer for answer in record.answers}
    lamps = []
    for service in AI_SERVICES:
        answer = found.get(service.label)
        if answer is None:
            lamps.append(LampView(service.label, Cell.OFF, "まだ"))
        elif answer.gist is None and not record.is_old_form:
            lamps.append(LampView(service.label, Cell.WAIT, "? 読めない"))
        else:
            lamps.append(LampView(service.label, Cell.CLEAR, ""))
    return tuple(lamps)


def _source_text(record: AnalysisRecord, today: date) -> str:
    used_ai = "・".join(answer.ai_label for answer in record.answers)
    day = fmt.day_label(record.basis_date, today=today)
    return f"{record.name} ／ {day}のデータ ／ 使った AI: {used_ai}"


def _kind_text(record: AnalysisRecord) -> str:
    label = _KIND_LABEL.get(record.kind, record.kind)
    if record.counter_symbol is None:
        return label
    return f"{label}（相手 {record.counter_symbol}）"


def _row(record: AnalysisRecord, today: date) -> HistoryRowView:
    return HistoryRowView(
        row_id=f"{record.ticker}-{fmt.ymd(record.analyzed_on)}",
        ticker=record.ticker,
        name=record.name,
        date_text=fmt.short_day(record.analyzed_on, today=today),
        kind_text=_kind_text(record),
        lines=_lines(record),
        lamps=_lamps(record),
        answers=_answers(record),
        source_text=_source_text(record, today),
    )


def _hero(records: tuple[AnalysisRecord, ...], today: date) -> HeroView:
    """主役は、いちばん新しい読み。区画 1 つ＝3 社の 1 社。"""
    latest = next((record for record in records if not record.is_old_form), None)
    if latest is None:
        return HeroView(
            view="close",
            title=f"記録　{NO_READING}",
            gauges=(count_gauge([Cell.OFF] * len(AI_SERVICES), names=[s.label for s in AI_SERVICES]),),
            symbol="",
            word="最新の解説",
            sentence=NO_READING,
            is_part=True,
        )
    lamps = _lamps(latest)
    return HeroView(
        view="close",
        title=f"記録　最新の解説 {latest.ticker}",
        gauges=(count_gauge([Cell(lamp.cell) for lamp in lamps], names=[lamp.name for lamp in lamps]),),
        symbol="",
        word="最新の解説",
        number=latest.ticker,
        number_label=_KIND_LABEL.get(latest.kind, latest.kind),
        lines=(HeroLine(latest.headline or UNREADABLE_TEXT),),
        date_text=fmt.day_label(latest.analyzed_on, today=today),
        is_part=True,
    )


def build_history(
    snapshot: HistorySnapshot,
    *,
    ticker: str,
    query: Mapping[str, str],
    performance_line: str = PERFORMANCE_LINE,
) -> HistoryView:
    state = resolve_history_state(snapshot)

    if state is ListState.LOADING:
        return HistoryView(state, FrameView(Tab.RECORDS, "記録"), snapshot.is_sample, show_skeleton=True)

    if state is ListState.ERROR:
        return HistoryView(
            state,
            FrameView(Tab.RECORDS, "記録"),
            snapshot.is_sample,
            error=ErrorCardView(
                message="データを取得できませんでした。",
                items=snapshot.error_unavailable_items,
                no_previous_note=None,
            ),
        )

    today = (
        today_jst()
        if snapshot.updated_at is None
        else snapshot.updated_at.replace(tzinfo=UTC).astimezone(JST).date()
    )
    records = _sorted_records(snapshot)
    params = _normalized(query, ticker)
    chips = _chips(params, ticker, history_tickers(snapshot))
    filtered = tuple(r for r in records if ticker == ALL_TICKER or r.ticker == ticker)
    rows = tuple(_row(r, today) for r in filtered if not r.is_old_form)
    old_rows = tuple(_row(r, today) for r in filtered if r.is_old_form)

    return HistoryView(
        state,
        FrameView(Tab.RECORDS, "記録", has_hero=True),
        snapshot.is_sample,
        hero=_hero(records, today),
        performance_line=performance_line,
        ticker_chips=chips,
        many_chips=len(chips) > PICK_CHIPS,
        count_text=f"{len(filtered)}件" if filtered else None,
        # EMPTY でもチップは出す。切替手段まで消すと行き止まりになる（仕様 2章）
        empty_text=EMPTY_TEXT if state is ListState.EMPTY else None,
        # 絞り込み0件は EMPTY ではない。データはある（仕様 4章）
        filtered_empty_text=FILTERED_EMPTY_TEXT if state is not ListState.EMPTY and not filtered else None,
        rows=rows,
        old_rows=old_rows,
        old_title=f"前の書式の記録 {len(old_rows)}件",
        old_open=not rows,
    )
