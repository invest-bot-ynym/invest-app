"""「仮説を作る」の画面 `/holdings/{ticker}/thesis` の組み立て（作り直し③ 設計 11-1・11-2）。

DB もテンプレートも触らない純粋関数。3 社の下書きは社ごとに並べるだけで、まとめず、順位も付けない。
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime

from src.ai.answer_check import check_from_json, notices
from src.ai.private_words import PrivateValues, private_hits
from src.ai.services import AI_SERVICES
from src.ai.thesis_answer import draft_from_json, why_not_adoptable
from src.analysis.judgement import Verdict
from src.analysis.thesis_checks import (
    ThesisNumbers,
    ThesisType,
    break_parts,
    watchable_breaks,
    watchable_confirms,
)
from src.domain.clock import JST
from src.domain.labels import REGISTERED_TEXT
from src.domain.thesis import ThesisDraft
from src.storage.analysis_repo import StoredAnswer
from src.storage.theses_repo import CloseReason, StoredThesis
from src.view import format as fmt
from src.view.holding_detail import CANDIDATE_THESIS_TEXT
from src.view.nav import build_nav
from src.view.sections import NavItem
from src.view.thesis_lines import WatchLine, break_lines, confirm_lines

NO_THESIS_TEXT = "仮説はまだありません"
COMPANY_NOTE = "見張るのは会社全体の数字で、選んだ事業の数字ではありません。決まりの値は仮です"
NO_MEMO_TEXT = "先に会社の資料を読んでメモを残すと、下書きがよくなります（無くても頼めます）"
REBASE_TEXT = "作り直すと、この値が基準になります"
NO_DATA_TEXT = "決算のデータがまだ無いので採れません"
UNWATCHABLE_TEXT = "この会社は、数字で見張れる条件がありません。採っても、合図は「判定できない」のままです"
STALL_ONLY_MARGIN_TEXT = "停滞の合図は、粗利益率が下がったときだけ出ます"
ALREADY_BROKEN_TEXT = (
    "! 今の数字で、もう崩れの条件に当たっています。"
    "採ると、次の決算でもそのままなら「仮説の崩れ」の合図が出ます"
)
NOT_PASTED_TEXT = "まだ貼っていません"
NONE_ADOPTABLE_TEXT = "選べる下書きがありません。資料メモを足して頼み直すか、もう一度貼ってください"

_CLOSED_TEXT = {
    CloseReason.REPLACED: "作り直した",
    CloseReason.SOLD: "全部売った",
    CloseReason.CARRIED: "持ち始めて引き継いだ",
}


@dataclass(frozen=True)
class CompanyBasis:
    """今の会社の材料のうち、仮説の基準にするもの。"""

    numbers: ThesisNumbers
    accn: str | None
    period_end: date


@dataclass(frozen=True)
class TextBlock:
    """下書きの「何が伸びるか」のほかの項目（折りたたんで出す）。"""

    label: str
    text: str


@dataclass(frozen=True)
class CurrentView:
    what_grows: str
    source_label: str
    adopted_text: str
    basis_text: str
    confirms: tuple[WatchLine, ...]
    breaks: tuple[WatchLine, ...]
    blocks: tuple[TextBlock, ...]


@dataclass(frozen=True)
class WatchView:
    """今採ると見張ることになる数字。今の数字を、置いた時と今の両方として渡した行。"""

    basis_text: str
    confirms: tuple[WatchLine, ...]
    breaks: tuple[WatchLine, ...]
    notes: tuple[str, ...]


@dataclass(frozen=True)
class DraftView:
    """1 社の下書き。`action` があれば選べる。`reason_text` と `error_text` はどちらか一方だけ出す。"""

    service: str
    label: str
    is_pasted: bool
    what_grows: str | None
    blocks: tuple[TextBlock, ...]
    notices: tuple[str, ...]
    action: str | None
    reason_text: str | None
    error_text: str | None


@dataclass(frozen=True)
class ClosedView:
    what_grows: str
    adopted_text: str
    closed_text: str


@dataclass(frozen=True)
class ThesisPageView:
    """`current` が None なら今の仮説が無い。`watch` が None なら決算のデータが無い。

    `company_note` は、今の仮説の節（無ければ見張る数字の節）に添える。
    """

    ticker: str
    name: str
    nav: tuple[NavItem, ...]
    current: CurrentView | None
    no_thesis_text: str
    candidate_what_grows: str | None  # 今の仮説が無く、候補の時の仮説だけがあるとき
    company_note: str
    memo_text: str
    watch: WatchView | None
    no_data_text: str
    rebase_text: str | None
    drafts: tuple[DraftView, ...]
    not_pasted_text: str
    none_adoptable_text: str | None
    closed: tuple[ClosedView, ...]
    saved_text: str | None


def _japan_date(value: datetime) -> str:
    """naive UTC の時刻を、日本の日付にする。"""
    return fmt.ymd(value.replace(tzinfo=UTC).astimezone(JST).date())


def _service_label(key: str) -> str:
    return next((s.label for s in AI_SERVICES if s.key == key), key)


def _blocks(draft: ThesisDraft) -> tuple[TextBlock, ...]:
    items = (
        ("その根拠", draft.basis),
        ("数字への表れ方", draft.in_numbers),
        ("資料から言えないこと", draft.unknowns),
        ("崩れたと分かる出来事", draft.break_events),
    )
    return tuple(TextBlock(label, text) for label, text in items if text)


def _current(thesis: StoredThesis, now: ThesisNumbers | None) -> CurrentView:
    return CurrentView(
        what_grows=thesis.what_grows,
        source_label=f"{_service_label(thesis.source)} の下書き",
        adopted_text=_japan_date(thesis.adopted_at),
        basis_text=fmt.ymd(thesis.basis_period_end),
        confirms=confirm_lines(thesis.baseline, now, values=thesis.values),
        breaks=break_lines(thesis.baseline, now, values=thesis.values),
        blocks=_blocks(thesis.draft),
    )


def _watch_notes(numbers: ThesisNumbers) -> tuple[str, ...]:
    confirms = watchable_confirms(numbers)
    if not watchable_breaks(numbers) and not confirms:
        return (UNWATCHABLE_TEXT,)
    notes = []
    growth = numbers.revenue_growth
    # 置いた時の伸びが 0 以下だと、停滞は粗利益率の条件だけで決まる（粗利益率も無ければ出ない）
    if growth is not None and growth <= 0 and "margin" in confirms:
        notes.append(STALL_ONLY_MARGIN_TEXT)
    broken = break_parts(numbers, numbers, values=ThesisType()).values()
    if any(check.verdict is Verdict.MET for check in broken):
        notes.append(ALREADY_BROKEN_TEXT)
    return tuple(notes)


def _watch(basis: CompanyBasis) -> WatchView:
    values = ThesisType()
    return WatchView(
        basis_text=fmt.ymd(basis.period_end),
        confirms=confirm_lines(basis.numbers, basis.numbers, values=values),
        breaks=break_lines(basis.numbers, basis.numbers, values=values),
        notes=_watch_notes(basis.numbers),
    )


def _draft(
    ticker: str,
    service: str,
    label: str,
    answer: StoredAnswer | None,
    *,
    has_data: bool,
    private: PrivateValues,
    rejected: tuple[str, str] | None,
) -> tuple[DraftView, bool]:
    """（画面の形, 下書きの中身に選べない理由が無いか）。"""
    if answer is None:
        return DraftView(service, label, False, None, (), (), None, None, None), False
    draft = draft_from_json(answer.points_json)
    check = check_from_json(answer.check_json)
    hits = () if draft is None else private_hits(draft.what_grows, private)
    reason = why_not_adoptable(draft, check, hits=hits)
    adoptable = reason is None
    if reason is None and not has_data:
        reason = NO_DATA_TEXT
    error = rejected[1] if rejected is not None and rejected[0] == service else None
    action = None
    if reason is None and error is None:
        action = f"/holdings/{ticker}/thesis/adopt/{answer.prompt_id}/{service}"
    what_grows = None if draft is None else draft.what_grows
    blocks = () if draft is None else _blocks(draft)
    if check is not None and check.advice and what_grows is not None:
        # 行動の勧めがある下書きは、開くまで文を出さない（持っている銘柄の回答と同じ。設計 7-2）。
        # 見つかったことは、選べない理由の 1 行で出す
        blocks = (TextBlock("何が伸びるか", what_grows), *blocks)
        what_grows = None
        check = replace(check, advice=())
    view = DraftView(
        service=service,
        label=label,
        is_pasted=True,
        what_grows=what_grows,
        blocks=blocks,
        notices=() if check is None else notices(check, {}),
        action=action,
        reason_text=None if error is not None else reason,
        error_text=error,
    )
    return view, adoptable


def _closed(thesis: StoredThesis) -> ClosedView:
    reason = thesis.closed_reason
    text = "" if reason is None else _CLOSED_TEXT[reason]
    day = "" if thesis.closed_at is None else _japan_date(thesis.closed_at)
    return ClosedView(thesis.what_grows, _japan_date(thesis.adopted_at), f"{day}（{text}）")


def build_thesis_page(
    *,
    ticker: str,
    name: str,
    is_holding: bool,
    current: StoredThesis | None,
    candidate_what_grows: str | None = None,
    basis: CompanyBasis | None,
    memo_count: int,
    answers: Sequence[StoredAnswer],
    closed: Sequence[StoredThesis],
    private: PrivateValues,
    rejected: tuple[str, str] | None = None,
    registered: bool = False,
) -> ThesisPageView:
    """`answers` は社ごとに 1 つまで。`rejected` は採れなかった社の鍵と理由。"""
    by_service = {answer.ai_service: answer for answer in answers}
    drafts = [
        _draft(
            ticker,
            service.key,
            service.label,
            by_service.get(service.key),
            has_data=basis is not None,
            private=private,
            rejected=rejected,
        )
        for service in AI_SERVICES
    ]
    none_adoptable = bool(by_service) and not any(adoptable for _, adoptable in drafts)
    return ThesisPageView(
        ticker=ticker,
        name=name,
        nav=build_nav("/holdings" if is_holding else "/screening"),
        current=None if current is None else _current(current, None if basis is None else basis.numbers),
        no_thesis_text=NO_THESIS_TEXT if candidate_what_grows is None else CANDIDATE_THESIS_TEXT,
        candidate_what_grows=candidate_what_grows,
        company_note=COMPANY_NOTE,
        memo_text=f"本文に入る資料メモは {memo_count} 件です" if memo_count else NO_MEMO_TEXT,
        watch=None if basis is None else _watch(basis),
        no_data_text=NO_DATA_TEXT,
        rebase_text=None if current is None else REBASE_TEXT,
        drafts=tuple(view for view, _ in drafts),
        not_pasted_text=NOT_PASTED_TEXT,
        none_adoptable_text=NONE_ADOPTABLE_TEXT if none_adoptable else None,
        closed=tuple(_closed(thesis) for thesis in closed),
        saved_text=REGISTERED_TEXT if registered else None,
    )
