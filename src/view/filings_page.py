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
from src.view.holding_detail import FILING_NO_ITEMS, FILING_UNKNOWN_ITEMS
from src.view.nav import build_nav
from src.view.sections import NavItem

MEMO_MAX = 1000
PLACE_MAX = 200
EMPTY_ERROR = "答えを貼り付けてください"
NOT_ANSWER_ERROR = "質問か URL が貼られています。Notebook の答えをコピーしてから、もう一度押してください"
PLACE_ERROR = f"{PLACE_MAX} 字までです"
ETF_TEXT = "ETF には、会社の資料を読む質問がありません"
NO_DOCUMENTS_TEXT = "? 書類の一覧がありません"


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
    nav: tuple[NavItem, ...]
    back_href: str
    etf_text: str | None
    empty_text: str | None
    documents: tuple[DocumentView, ...]
    selected: SelectedView | None
    memo_action: str
    questions: tuple[QuestionView, ...]
    memos: tuple[MemoView, ...]
    saved_text: str | None


def _document_label(document: FilingDocument) -> str:
    return f"{document.form} {fmt.ymd(document.filed)} 提出"


def _detail(document: FilingDocument) -> str | None:
    if document.form not in ("8-K", "8-K/A"):
        return None
    if document.items is None:
        return FILING_UNKNOWN_ITEMS
    return "・".join(item_labels(document.items)) or FILING_NO_ITEMS


def _saved_text(memos: Sequence[StoredMemo], accn: str, question_key: str) -> str | None:
    saved = [m.created_at for m in memos if (m.accn, m.question_key) == (accn, question_key)]
    if not saved:
        return None
    return f"✓ 保存済み（{len(saved)} 件・{fmt.ymd_hm(max(saved))}）。下の「資料メモ」で読めます"


def _questions(
    segment: Segment, document: FilingDocument, memos: Sequence[StoredMemo], rejected: RejectedMemo | None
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
                saved_text=_saved_text(memos, document.accn, question.key),
                copy_text=question_text(question),
                memo_text="" if kept is None else kept.memo_text,
                place="" if kept is None else kept.place,
                error_text=None if kept is None else kept.error_text,
            )
        )
    return tuple(views)


def _memo(ticker: str, memo: StoredMemo, in_prompt: bool) -> MemoView:
    base = f"/holdings/{ticker}/filings/memos/{memo.id}"
    used = memo.use_in_prompt
    return MemoView(
        title=f"{memo.form} {fmt.ymd(memo.filed)} 提出",
        question=question_label(memo.question_key) or memo.question_key,
        text=memo.memo_text,
        place=memo.place,
        use_text=f"AI への本文に入れる: {'入れている' if used else '入れていない'}",
        next_text="次の本文に入ります" if in_prompt else None,
        use_action=f"{base}/use",
        use_value="0" if used else "1",
        use_button="本文に入れない" if used else "本文に入れる",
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
) -> FilingsPageView:
    """`doc` は選んだ書類の番号。一覧に無ければ先頭（10-K、無ければ 10-Q、無ければ新しい 8-K）を選ぶ。"""
    if is_etf:
        documents, memos = (), ()
    selected = next((d for d in documents if d.accn == doc), documents[0] if documents else None)
    return FilingsPageView(
        ticker=ticker,
        name=name,
        nav=build_nav("/holdings" if is_holding else "/screening"),
        back_href=f"/holdings/{ticker}",
        etf_text=ETF_TEXT if is_etf else None,
        empty_text=None if documents else NO_DOCUMENTS_TEXT,
        documents=tuple(
            DocumentView(
                label=_document_label(d),
                detail=_detail(d),
                href=f"/holdings/{ticker}/filings?doc={d.accn}",
                is_selected=selected is not None and d.accn == selected.accn,
            )
            for d in documents
        ),
        selected=None
        if selected is None
        else SelectedView(
            label=_document_label(selected),
            form=selected.form,
            filed=selected.filed.isoformat(),
            accn=selected.accn,
            source_url=selected.source_url,
            index_url=selected.index_url,
        ),
        memo_action=f"/holdings/{ticker}/filings/memos",
        questions=() if selected is None else _questions(segment, selected, memos, rejected),
        memos=tuple(_memo(ticker, memo, memo.id in prompt_memo_ids) for memo in memos),
        saved_text=REGISTERED_TEXT if registered else None,
    )
