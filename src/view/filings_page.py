"""「資料を読む」の画面 `/holdings/{ticker}/filings` の組み立て（作り直し③ 設計 10 章）。

DB もテンプレートも触らない純粋関数。
"""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import date

from src.ai.filing_questions import (
    FilingQuestion,
    question_label,
    question_text,
    questions_for,
)
from src.analysis.segments import Segment
from src.domain.labels import REGISTERED_TEXT
from src.market.filing_documents import FilingDocument
from src.market.sec_daily.filings_8k import item_labels
from src.storage.filing_memos_repo import StoredMemo
from src.view import format as fmt
from src.view.nav import FrameView, Tab, prompt_href
from src.view.prompt_page import today_jst, when_text
from src.view.signal_evidence import FILING_NO_ITEMS, FILING_UNKNOWN_ITEMS

MEMO_MAX = 1000
PLACE_MAX = 200
EMPTY_ERROR = "答えを貼り付けてください"
NOT_ANSWER_ERROR = "質問か URL が貼られています。Notebook の答えをコピーしてから、もう一度押してください"
PLACE_ERROR = f"{PLACE_MAX} 字までです"
ETF_TEXT = "ETF には、会社の資料を読む質問がありません"
NO_DOCUMENTS_TEXT = "? 書類の一覧がありません"
FILINGS_UNREAD_TEXT = "? 会社の発表（8-K）を取得できていません"


def too_long_text(length: int) -> str:
    return f"{MEMO_MAX:,} 字までです（今は {length:,} 字）"


def private_text(hits: Sequence[str]) -> str:
    shown = "".join(f"「{hit}」" for hit in hits)
    return f"自分の買値か買った日と同じ数字・日付があります（{shown}）。消してから保存してください"


@dataclass(frozen=True)
class RejectedMemo:
    """保存しなかったメモ。選んでいた書類・質問・入力を画面に残す。"""

    form: str
    filed: date
    accn: str
    question_key: str
    memo_text: str
    place: str
    error_text: str


@dataclass(frozen=True)
class DocumentView:
    label: str
    filed_text: str
    detail: str | None  # 8-K の項目の名前
    href: str
    is_selected: bool


@dataclass(frozen=True)
class SelectedView:
    label: str
    form: str
    filed: str  # ISO（保存の隠しの値）
    accn: str
    source_url: str
    index_url: str


@dataclass(frozen=True)
class QuestionView:
    key: str
    text: str
    saved_text: str | None  # この書類のこの質問に、保存した答えがあるとき
    copy_text: str
    memo_text: str
    place: str
    error_text: str | None


@dataclass(frozen=True)
class MemoView:
    title: str
    question: str
    text: str
    place: str | None
    use_text: str
    next_text: str | None
    use_action: str
    use_value: str
    use_button: str
    delete_action: str


@dataclass(frozen=True)
class FilingsPageView:
    """`etf_text` があれば、ほかの欄は出さない。`selected` が None なら書類が無い。"""

    ticker: str
    name: str
    frame: FrameView
    back_href: str
    etf_text: str | None
    empty_text: str | None
    missing_text: str | None  # 8-K の一覧を読めていないとき
    documents: tuple[DocumentView, ...]
    selected: SelectedView | None
    memo_action: str
    questions: tuple[QuestionView, ...]
    memos: tuple[MemoView, ...]
    saved_text: str | None


_FORM_NAMES = {
    "10-K": "年の決算書（10-K）",
    "10-Q": "四半期の決算書（10-Q）",
    "8-K": "会社の発表（8-K）",
    "8-K/A": "会社の発表の訂正（8-K/A）",
}


def _form_name(form: str) -> str:
    return _FORM_NAMES.get(form, form)


def _filed_text(filed: date, today: date) -> str:
    year = "" if filed.year == today.year else f"{filed.year}年"
    return f"{year}{fmt.month_day(filed)}"


def _detail(document: FilingDocument) -> str | None:
    if document.form not in ("8-K", "8-K/A"):
        return None
    if document.items is None:
        return FILING_UNKNOWN_ITEMS
    return "・".join(item_labels(document.items)) or FILING_NO_ITEMS


def _saved_text(
    memos: Sequence[StoredMemo], accn: str, question_key: str, today: date
) -> str | None:
    saved = [m.created_at for m in memos if (m.accn, m.question_key) == (accn, question_key)]
    if not saved:
        return None
    return f"✓ 保存済み（{len(saved)} 件・{when_text(max(saved), today=today)}）。下の「メモ」で読めます"


def _questions(
    segment: Segment,
    document: FilingDocument,
    memos: Sequence[StoredMemo],
    rejected: RejectedMemo | None,
    today: date,
) -> tuple[QuestionView, ...]:
    questions = list(questions_for(segment, document.form))
    if rejected is not None and rejected.question_key not in {q.key for q in questions}:
        # 画面を開いた後に枠が変わっても、入力の欄を残す
        label = question_label(rejected.question_key)
        if label is not None:
            questions.append(FilingQuestion(rejected.question_key, label))
    views = []
    for question in questions:
        kept = rejected if rejected is not None and rejected.question_key == question.key else None
        views.append(
            QuestionView(
                key=question.key,
                text=question.text,
                saved_text=_saved_text(memos, document.accn, question.key, today),
                copy_text=question_text(question),
                memo_text="" if kept is None else kept.memo_text,
                place="" if kept is None else kept.place,
                error_text=None if kept is None else kept.error_text,
            )
        )
    return tuple(views)


def _memo(ticker: str, memo: StoredMemo, in_prompt: bool, today: date) -> MemoView:
    base = f"/holdings/{ticker}/filings/memos/{memo.id}"
    used = memo.use_in_prompt
    return MemoView(
        title=f"{_form_name(memo.form)}・{_filed_text(memo.filed, today)}",
        question=question_label(memo.question_key) or memo.question_key,
        text=memo.memo_text,
        place=memo.place,
        use_text=f"AI に渡す文に{'入れています' if used else '入れていません'}",
        next_text="次に作る文に入ります" if in_prompt else None,
        use_action=f"{base}/use",
        use_value="0" if used else "1",
        use_button="AI に渡す文から外す" if used else "AI に渡す文に入れる",
        delete_action=f"{base}/delete",
    )


def build_filings_page(
    *,
    ticker: str,
    name: str,
    is_holding: bool,
    is_etf: bool,
    segment: Segment,
    documents: Sequence[FilingDocument],
    memos: Sequence[StoredMemo],
    prompt_memo_ids: Collection[int],
    doc: str | None = None,
    rejected: RejectedMemo | None = None,
    registered: bool = False,
    is_filings_unread: bool = False,
    today: date | None = None,
) -> FilingsPageView:
    """`doc` は選んだ書類の番号。一覧に無ければ先頭（10-K、無ければ 10-Q、無ければ新しい 8-K）を選ぶ。"""
    day = today or today_jst()
    if is_etf:
        documents, memos = (), ()
    selected = next((d for d in documents if d.accn == doc), documents[0] if documents else None)
    return FilingsPageView(
        ticker=ticker,
        name=name,
        frame=FrameView(
            Tab.STOCKS if is_holding else Tab.PICKS,
            "決算の資料",
            back_href=f"/holdings/{ticker}",
            ticker=ticker,
            ask_href=prompt_href(ticker, is_etf=is_etf),
        ),
        back_href=f"/holdings/{ticker}",
        etf_text=ETF_TEXT if is_etf else None,
        empty_text=None if documents else NO_DOCUMENTS_TEXT,
        missing_text=FILINGS_UNREAD_TEXT if is_filings_unread else None,
        documents=tuple(
            DocumentView(
                label=_form_name(d.form),
                filed_text=f"{_filed_text(d.filed, day)} 提出",
                detail=_detail(d),
                href=f"/holdings/{ticker}/filings?doc={d.accn}",
                is_selected=selected is not None and d.accn == selected.accn,
            )
            for d in documents
        ),
        selected=None
        if selected is None
        else SelectedView(
            label=f"{_form_name(selected.form)}・{_filed_text(selected.filed, day)}",
            form=selected.form,
            filed=selected.filed.isoformat(),
            accn=selected.accn,
            source_url=selected.source_url,
            index_url=selected.index_url,
        ),
        memo_action=f"/holdings/{ticker}/filings/memos",
        questions=()
        if selected is None
        else _questions(segment, selected, memos, rejected, day),
        memos=tuple(_memo(ticker, memo, memo.id in prompt_memo_ids, day) for memo in memos),
        saved_text=REGISTERED_TEXT if registered else None,
    )
