"""「仮説」の画面 `/holdings/{ticker}/thesis` の組み立て（作り直し③ 設計 11-1・11-2。形は作り直し④の部品の設計 3-6）。

主役は見張る数字の区画、下は「見張る数字」のものさしと「下書き」。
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
    quarters_since,
    watchable_breaks,
    watchable_confirms,
)
from src.domain.clock import JST
from src.domain.gauge import Cell
from src.domain.labels import REGISTERED_TEXT
from src.domain.thesis import ThesisDraft
from src.storage.analysis_repo import StoredAnswer
from src.storage.theses_repo import CloseReason, StoredThesis
from src.view import format as fmt
from src.view.hero import HeroLine, HeroView, count_gauge
from src.view.inputs import CANDIDATE_THESIS_TEXT
from src.view.nav import FrameView, Tab
from src.view.prompt_page import today_jst
from src.view.thesis_lines import WatchLine, break_lines, confirm_lines
from src.view.thesis_scales import WatchItem, watch_items

COMPANY_NOTE = "見張るのは会社全体の数字です。事業ごとの数字ではありません。決まりの値は仮です"
NO_MEMO_TEXT = "資料を読むと、下書きがよくなります"
REBASE_TEXT = "作り直すと、この値が基準になります"
NO_DATA_TEXT = "決算のデータがまだ無いので選べません"
UNWATCHABLE_TEXT = "数字で見張れる条件がありません。選んでも「判定できない」のままです"
STALL_ONLY_MARGIN_TEXT = "停滞の合図は、粗利益率が下がったときだけ出ます"
ALREADY_BROKEN_TEXT = (
    "! 今の数字が、もう崩れの条件に当たっています。"
    "次の決算も同じなら「仮説の崩れ」の合図が出ます"
)
NOT_PASTED_TEXT = "まだ保存していません"
NONE_ADOPTABLE_TEXT = "選べる下書きがありません。メモを足すか、もう一度頼んでください"
WAITING_TEXT = "次の決算を待っています"
NO_WATCH_SENTENCE = "何が伸びる会社か、まだ決めていません"
_HERO_LIMIT = 40  # 主役に出す仮説の文の長さ。長い文は切り、下の節に全部を出す

_CLOSED_TEXT = {
    CloseReason.REPLACED: "作り直した",
    CloseReason.SOLD: "売却した",
    CloseReason.CARRIED: "購入して引き継いだ",
}
_CELL = {"－": Cell.CLEAR, "!": Cell.OFF, "?": Cell.WAIT}
_WATCHED = 5  # 確かめる数字 2 つと、崩れた条件 3 つ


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
    what_grows: str | None  # 主役に全部は入らない長い文だけ
    source_label: str
    adopted_text: str
    basis_text: str
    items: tuple[WatchItem, ...]
    confirms: tuple[WatchLine, ...]
    breaks: tuple[WatchLine, ...]
    blocks: tuple[TextBlock, ...]


@dataclass(frozen=True)
class WatchView:
    """今採ると見張ることになる数字。今の数字を、置いた時と今の両方として渡した行。"""

    basis_text: str
    items: tuple[WatchItem, ...]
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
    frame: FrameView
    hero: HeroView
    current: CurrentView | None
    candidate_note: str | None  # 候補の時の仮説だけがあるときの 1 文
    candidate_what_grows: str | None  # 今の仮説が無く、候補の時の仮説だけがあるとき
    company_note: str
    memo_text: str
    has_memo: bool
    has_answers: bool
    watch: WatchView | None
    no_data_text: str
    rebase_text: str | None
    drafts: tuple[DraftView, ...]
    not_pasted_text: str
    none_adoptable_text: str | None
    closed: tuple[ClosedView, ...]
    saved_text: str | None


def _day(value: datetime, today: date) -> str:
    """naive UTC の時刻を、日本の日付にする。"""
    return fmt.day_label(value.replace(tzinfo=UTC).astimezone(JST).date(), today=today)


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


# ---- 今の仮説と、見張る数字 ----


def _is_waiting(thesis: StoredThesis, basis: CompanyBasis | None) -> bool:
    """仮説を置いた決算より後の決算がまだ無い。"""
    return basis is not None and quarters_since(thesis.basis_period_end, basis.period_end) == 0


def _current(thesis: StoredThesis, basis: CompanyBasis | None, today: date) -> CurrentView:
    now = None if basis is None else basis.numbers
    return CurrentView(
        what_grows=thesis.what_grows if len(thesis.what_grows) > _HERO_LIMIT else None,
        source_label=f"{_service_label(thesis.source)} の下書き",
        adopted_text=_day(thesis.adopted_at, today),
        basis_text=fmt.fiscal_period(thesis.basis_period_end),
        items=watch_items(thesis.baseline, now, thesis.values),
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
    numbers = basis.numbers
    return WatchView(
        basis_text=fmt.fiscal_period(basis.period_end),
        items=watch_items(numbers, numbers, values),
        confirms=confirm_lines(numbers, numbers, values=values),
        breaks=break_lines(numbers, numbers, values=values),
        notes=_watch_notes(numbers),
    )


def _cells(thesis: StoredThesis | None, basis: CompanyBasis | None) -> tuple[Cell, ...]:
    """区画 1 つ＝見張る数字 1 つ。仮説が無い・決算を待っている・値が無いときは曇る。"""
    if thesis is None or basis is None or _is_waiting(thesis, basis):
        return (Cell.WAIT,) * _WATCHED
    lines = (
        *confirm_lines(thesis.baseline, basis.numbers, values=thesis.values),
        *break_lines(thesis.baseline, basis.numbers, values=thesis.values),
    )
    return tuple(_CELL[line.symbol] for line in lines)


def _hero(
    ticker: str, thesis: StoredThesis | None, basis: CompanyBasis | None, today: date
) -> HeroView:
    gauges = (count_gauge(_cells(thesis, basis)),)
    if thesis is None:
        word = "仮説なし"
        return HeroView(
            view="close",
            title=f"{ticker} 仮説　{word}",
            gauges=gauges,
            symbol="?",
            word=word,
            sentence=NO_WATCH_SENTENCE,
            lines=(
                HeroLine("会社の「何が伸びるか」を 1 つ決めます"),
                HeroLine("決算のたびに、数字で見張ります"),
            ),
            is_part=True,
        )
    word = "見張っている仮説"
    return HeroView(
        view="close",
        title=f"{ticker} 仮説　{word}",
        gauges=gauges,
        symbol="",
        word=word,
        sentence=thesis.what_grows
        if len(thesis.what_grows) <= _HERO_LIMIT
        else f"{thesis.what_grows[:_HERO_LIMIT]}…",
        lines=(HeroLine(WAITING_TEXT),) if _is_waiting(thesis, basis) else (),
        is_part=True,
    )


# ---- 下書き ----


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


def _closed(thesis: StoredThesis, today: date) -> ClosedView:
    reason = thesis.closed_reason
    text = "" if reason is None else _CLOSED_TEXT[reason]
    day = "" if thesis.closed_at is None else _day(thesis.closed_at, today)
    return ClosedView(thesis.what_grows, _day(thesis.adopted_at, today), f"{day}（{text}）")


def build_thesis_page(
    *,
    ticker: str,
    name: str,
    current: StoredThesis | None,
    candidate_what_grows: str | None = None,
    basis: CompanyBasis | None,
    memo_count: int,
    answers: Sequence[StoredAnswer],
    closed: Sequence[StoredThesis],
    private: PrivateValues,
    rejected: tuple[str, str] | None = None,
    registered: bool = False,
    today: date | None = None,
) -> ThesisPageView:
    """`answers` は社ごとに 1 つまで。`rejected` は採れなかった社の鍵と理由。"""
    day = today or today_jst()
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
        frame=FrameView(
            Tab.ASK, "仮説", back_href=f"/holdings/{ticker}", ticker=ticker, has_hero=True
        ),
        hero=_hero(ticker, current, basis, day),
        current=None if current is None else _current(current, basis, day),
        candidate_note=None if candidate_what_grows is None else CANDIDATE_THESIS_TEXT,
        candidate_what_grows=candidate_what_grows,
        company_note=COMPANY_NOTE,
        memo_text=f"AI に渡す文にメモが {memo_count} 件入ります" if memo_count else NO_MEMO_TEXT,
        has_memo=memo_count > 0,
        has_answers=bool(by_service),
        watch=None if basis is None else _watch(basis),
        no_data_text=NO_DATA_TEXT,
        rebase_text=None if current is None else REBASE_TEXT,
        drafts=tuple(view for view, _ in drafts),
        not_pasted_text=NOT_PASTED_TEXT,
        none_adoptable_text=NONE_ADOPTABLE_TEXT if none_adoptable else None,
        closed=tuple(_closed(thesis, day) for thesis in closed),
        saved_text=REGISTERED_TEXT if registered else None,
    )
