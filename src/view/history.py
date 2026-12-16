"""検証記録画面の表示用データを組み立てる。
仕様 docs/specs/2026-07-31-history-screen-design.md。

文字列化はここだけ。テンプレートは描くだけにする。
"""

from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlencode

from src.ai.compare import EVALUATION_LABEL
from src.ai.services import AI_SERVICES
from src.domain.history import (
    AnalysisEvaluation,
    AnalysisKind,
    AnalysisRecord,
    AnswerDigest,
    ChangeKind,
    HistorySnapshot,
    resolve_history_state,
)
from src.domain.list_state import ListState
from src.view import format as fmt
from src.view.badge import Status, StatusBadge
from src.view.common import ListCommon
from src.view.nav import build_nav
from src.view.sections import ErrorCardView, LinkChipView, NavItem

PATH = "/history"
ALL_TICKER = "all"

EMPTY_TEXT = "まだ分析がありません"
FILTERED_EMPTY_TEXT = "この銘柄の分析はまだありません"

_KIND_LABEL: dict[AnalysisKind, str] = {
    AnalysisKind.REGULAR: "通常分析",
    AnalysisKind.EARNINGS: "決算分析",
    AnalysisKind.EARNINGS_COMPARE: "前回決算との比較",
    AnalysisKind.DIVIDEND_SAFETY: "配当安全性",
    AnalysisKind.COUNTER_VIEW: "反対意見",
    AnalysisKind.THESIS_CHECK: "投資仮説チェック",
    AnalysisKind.STOCK_COMPARE: "銘柄比較",
}

# 語（「良好」等）は `src/ai/compare.py` の EVALUATION_LABEL に一本化（domain/ai 側から
# view を import しないで済むよう、表示の文字列はそちらを正本にしてここから参照する）。
# Status（記号・色）は view 側の概念なのでここに残す。公開名（`src/view/ai_opinions.py`
# からも参照する。設計 B5。重複させない）
EVALUATION_STATUS: dict[AnalysisEvaluation, Status] = {
    AnalysisEvaluation.GOOD: Status.IMPROVED,
    AnalysisEvaluation.STEADY: Status.UNCHANGED,
    AnalysisEvaluation.CAUTION: Status.CAUTION,
    AnalysisEvaluation.WORSENED: Status.WORSENED,
    AnalysisEvaluation.UNKNOWN: Status.MISSING,
}

# change_between の結果（種類）→ Status。記号は _SYMBOL 側で一致させてあるので、
# change_text から先頭の記号を落としてそのまま label に使い直せる（設計 B6）
_CHANGE_STATUS: dict[ChangeKind, Status] = {
    ChangeKind.FIRST: Status.UNCHANGED,
    ChangeKind.NO_DATA: Status.MISSING,
    ChangeKind.SAME: Status.UNCHANGED,
    ChangeKind.IMPROVED: Status.IMPROVED,
    ChangeKind.WORSENED: Status.WORSENED,
    ChangeKind.MIXED: Status.CAUTION,
}

NOT_ATTACHED_LABEL = "未貼付"
UNREADABLE_LABEL = "読み取れず"
UNREADABLE_SUMMARY_TEXT = "? 読み取れませんでした"


@dataclass(frozen=True)
class HistoryAnswerView:
    """開いた中身の社ごとの30秒要約。"""

    ai_label: str
    summary_text: str


@dataclass(frozen=True)
class HistoryRowView:
    ticker: str
    name: str
    date_text: str
    kind_text: str
    # 社ごとの小さなバッジ（AI_SERVICES の順・3件固定。未貼付/読み取れずも含む）
    answer_badges: tuple[StatusBadge, ...]
    change_badge: StatusBadge
    # 開いた中身。貼られた社だけ（AI_SERVICES の順）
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


def _change_badge(record: AnalysisRecord) -> StatusBadge:
    """▲ <一言> / － <一言> / ▼ <一言> / － 初回 / ? データ不足（設計 B6）。

    `record.change_text` は `change_between` が返す確定文言（先頭に記号を持つ）。
    記号は `_CHANGE_STATUS` の Status から再現できるので、先頭の「記号＋空白」を
    落として label に渡す（二重に付けない）。
    """
    _, _, rest = record.change_text.partition(" ")
    return StatusBadge(status=_CHANGE_STATUS[record.change_kind], label=rest or record.change_text)


def _answer_badge(ai_label: str, digest: AnswerDigest | None) -> StatusBadge:
    """社ごとの小さなバッジ（`Claude ! 注意` 等。設計 B6）。"""
    prefix = f"{ai_label} "
    if digest is None:
        return StatusBadge(status=Status.UNCHANGED, label=NOT_ATTACHED_LABEL, prefix=prefix)
    if digest.evaluation is None:
        return StatusBadge(status=Status.MISSING, label=UNREADABLE_LABEL, prefix=prefix)
    return StatusBadge(
        status=EVALUATION_STATUS[digest.evaluation],
        label=EVALUATION_LABEL[digest.evaluation],
        prefix=prefix,
    )


def _answer_badges(record: AnalysisRecord) -> tuple[StatusBadge, ...]:
    by_label = {answer.ai_label: answer for answer in record.answers}
    return tuple(
        _answer_badge(service.label, by_label.get(service.label)) for service in AI_SERVICES
    )


def _answers(record: AnalysisRecord) -> tuple[HistoryAnswerView, ...]:
    """開いた中身の社ごとの30秒要約（貼られた社だけ）。"""
    return tuple(
        HistoryAnswerView(
            ai_label=answer.ai_label,
            summary_text=answer.summary if answer.summary is not None else UNREADABLE_SUMMARY_TEXT,
        )
        for answer in record.answers
    )


def _source_text(record: AnalysisRecord) -> str:
    used_ai = "・".join(answer.ai_label for answer in record.answers)
    return f"基準日: {fmt.ymd(record.basis_date)} ／ 使用AI: {used_ai}"


def _row(record: AnalysisRecord) -> HistoryRowView:
    return HistoryRowView(
        ticker=record.ticker,
        name=record.name,
        date_text=fmt.ymd(record.analyzed_on),
        kind_text=_KIND_LABEL[record.kind],
        answer_badges=_answer_badges(record),
        change_badge=_change_badge(record),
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
