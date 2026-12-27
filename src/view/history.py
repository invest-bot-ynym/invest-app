"""検証記録画面の表示用データを組み立てる。
仕様 docs/specs/2026-07-31-history-screen-design.md。

文字列化はここだけ。テンプレートは描くだけにする。
"""

from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlencode

from src.domain.history import AnalysisRecord, HistorySnapshot, resolve_history_state
from src.domain.list_state import ListState
from src.view import format as fmt
from src.view.common import ListCommon
from src.view.nav import build_nav
from src.view.sections import ErrorCardView, LinkChipView, NavItem

PATH = "/history"
ALL_TICKER = "all"

EMPTY_TEXT = "まだ分析がありません"
FILTERED_EMPTY_TEXT = "この銘柄の分析はまだありません"

# 知らない種類は、値をそのまま出す（後の版で足した種類の行があっても、画面を止めない）
_KIND_LABEL = {
    "holding": "持っている銘柄の読み",
    "candidate": "候補の材料の読み",
    "compare": "今の銘柄と候補の比べ",
    "regular": "前の形",
}

UNREADABLE_TEXT = "? 読み取れませんでした（原文を見てください）"


@dataclass(frozen=True)
class HistoryAnswerView:
    """開いた中身の 1 社ぶん。"""

    ai_label: str
    gist_text: str
    raw_text: str


@dataclass(frozen=True)
class HistoryRowView:
    """`lines` は閉じたままで見える行（見比べと前回からの変化。前の形では社ごとの見立ての 1 語）。"""

    ticker: str
    name: str
    date_text: str
    kind_text: str
    lines: tuple[str, ...]
    answers: tuple[HistoryAnswerView, ...]
    source_text: str


@dataclass(frozen=True)
class HistoryView:
    state: ListState
    nav: tuple[NavItem, ...]
    updated_at_text: str | None
    is_sample: bool
    # テンプレートに基本状態の分岐をさせない
    show_skeleton: bool = False
    ticker_chips: tuple[LinkChipView, ...] = ()
    count_text: str | None = None
    empty_text: str | None = None
    filtered_empty_text: str | None = None
    rows: tuple[HistoryRowView, ...] = ()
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


def _source_text(record: AnalysisRecord) -> str:
    used_ai = "・".join(answer.ai_label for answer in record.answers)
    return f"基準日: {fmt.ymd(record.basis_date)} ／ 使用AI: {used_ai}"


def _kind_text(record: AnalysisRecord) -> str:
    label = _KIND_LABEL.get(record.kind, record.kind)
    if record.counter_symbol is None:
        return label
    return f"{label}（A＝{record.ticker}・B＝{record.counter_symbol}）"


def _row(record: AnalysisRecord) -> HistoryRowView:
    return HistoryRowView(
        ticker=record.ticker,
        name=record.name,
        date_text=fmt.ymd(record.analyzed_on),
        kind_text=_kind_text(record),
        lines=_lines(record),
        answers=_answers(record),
        source_text=_source_text(record),
    )


def build_history(
    snapshot: HistorySnapshot,
    *,
    ticker: str,
    query: Mapping[str, str],
    current_path: str = PATH,
) -> HistoryView:
    state = resolve_history_state(snapshot)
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
        return HistoryView(**common, show_skeleton=True)

    if state is ListState.ERROR:
        return HistoryView(
            **common,
            error=ErrorCardView(
                message="データを取得できませんでした。",
                items=snapshot.error_unavailable_items,
                no_previous_note=None,
            ),
        )

    params = _normalized(query, ticker)
    chips = _chips(params, ticker, history_tickers(snapshot))

    if state is ListState.EMPTY:
        # EMPTY でもチップは出す。切替手段まで消すと行き止まりになる（仕様 2章）
        return HistoryView(**common, ticker_chips=chips, empty_text=EMPTY_TEXT)

    filtered = tuple(
        record
        for record in _sorted_records(snapshot)
        if ticker == ALL_TICKER or record.ticker == ticker
    )
    if not filtered:
        # 絞り込み0件は EMPTY ではない。データはある（仕様 4章）
        return HistoryView(
            **common, ticker_chips=chips, filtered_empty_text=FILTERED_EMPTY_TEXT
        )

    rows = tuple(_row(record) for record in filtered)
    return HistoryView(
        **common,
        ticker_chips=chips,
        count_text=f"{len(rows)}件",
        rows=rows,
    )
