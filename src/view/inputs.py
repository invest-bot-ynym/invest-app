"""銘柄ごとの「入力」の画面（`/holdings/{ticker}/input`）。形は `docs/design/2026-12-25-p4-parts.md` の 3-8。

打ち込む欄への入口は、全体の入力の画面（`src/view/settings.py`）とここだけに置く。
行はいつも同じ順で、名前と今の値を出す。押すと、その欄だけの画面が開く。
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from urllib.parse import quote

from src.analysis.segments import Segment
from src.domain.labels import SEGMENT_LABEL
from src.domain.types import EntryPriceSource, InstrumentStatus, SecurityKind
from src.storage.input_facts import InputFacts, asks_earnings, asks_thesis
from src.storage.instruments_repo import StoredInstrument
from src.view import format as fmt
from src.view.entry_values import REFERENCE_MARK
from src.view.instruments_form import EditPart, edit_path
from src.view.nav import FrameView, Tab

NOT_YET = "まだ"
CANDIDATE_THESIS_TEXT = "候補の時の仮説があります。multibagger へ移すときに使えます"
NOTICE_TEXTS: dict[str, str] = {
    "created": "登録しました",
    "updated": "保存しました",
    "held": "購入を記録しました",
    "undone": "取り消しました",
}

_KIND_TEXT = {SecurityKind.STOCK: "個別株", SecurityKind.ETF: "ETF"}


def input_path(ticker: str, notice: str | None = None) -> str:
    """その銘柄の入力の画面。`notice` は `NOTICE_TEXTS` の鍵。"""
    path = f"/holdings/{quote(ticker, safe='')}/input"
    return path if notice is None else f"{path}?{notice}=1"


def missing_inputs(
    stored: StoredInstrument, facts: InputFacts, *, today: date
) -> tuple[str, ...]:
    """保有銘柄の、合図の判定に要るのにまだの欄。候補には無い（core の買った日と買値は任意）。"""
    if stored.status is not InstrumentStatus.HOLDING:
        return ()
    names = []
    if stored.segment is not Segment.CORE and stored.entry_date is None:
        names.append("買った日")
    if stored.segment is Segment.ROTATION and stored.entry_price_micros is None:
        names.append("買値")
    if asks_earnings(stored) and (facts.earnings_date is None or facts.earnings_date < today):
        names.append("次の決算日")
    if stored.segment is Segment.MULTIBAGGER and asks_thesis(stored) and not facts.has_thesis:
        names.append("仮説")
    return tuple(names)


def missing_text(names: Sequence[str]) -> str | None:
    """「買った日・次の決算日が、まだです」。そろっていれば None。"""
    return f"{'・'.join(names)}が、まだです" if names else None


@dataclass(frozen=True)
class InputLinkView:
    """見る画面に置く「入力」の板。"""

    href: str
    line: str
    is_missing: bool


def input_link(stored: StoredInstrument, facts: InputFacts, *, today: date) -> InputLinkView:
    text = missing_text(missing_inputs(stored, facts, today=today))
    if text is not None:
        return InputLinkView(input_path(stored.ticker), text, True)
    line = "売却・買値・決算日・枠・メモ" if asks_earnings(stored) else "売却・買値・枠・メモ"
    if stored.status is not InstrumentStatus.HOLDING:
        line = "購入の記録・枠・メモ"
    return InputLinkView(input_path(stored.ticker), line, False)


@dataclass(frozen=True)
class InputRowView:
    """名前と今の値の 1 行。`href` が None の行は変えられない（`line` に理由）。"""

    key: str
    name: str
    value: str
    href: str | None
    is_missing: bool = False
    line: str | None = None


@dataclass(frozen=True)
class ActionView:
    href: str
    text: str
    line: str
    icon: str


@dataclass(frozen=True)
class UndoView:
    """取り消し。`fields` は、開いた後に記録が変わっていないかを確かめる値。"""

    action: str
    text: str
    line: str
    fields: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class InputPageView:
    ticker: str
    name: str
    frame: FrameView
    line: str
    is_missing: bool
    rows: tuple[InputRowView, ...]
    records: tuple[ActionView, ...]
    undos: tuple[UndoView, ...]
    delete_path: str
    saved_text: str | None = None


def _entry_rows(stored: StoredInstrument) -> list[InputRowView]:
    href = edit_path(stored.id, EditPart.ENTRY)
    day, micros = stored.entry_date, stored.entry_price_micros
    if micros is not None:
        price = fmt.unit_price(Decimal(micros) / 1_000_000)
        if stored.entry_price_source is not EntryPriceSource.FILL:
            price += REFERENCE_MARK
    else:
        price = NOT_YET if stored.segment is Segment.ROTATION else "なし"
    needs_day = stored.segment is not Segment.CORE
    return [
        InputRowView(
            "entry_date",
            "買った日",
            f"{day.year}年{fmt.month_day(day)}" if day else NOT_YET if needs_day else "なし",
            href,
            is_missing=day is None and needs_day,
            line="入れると、成績の画面に出ます" if day is None and not needs_day else None,
        ),
        InputRowView(
            "entry_price",
            "1 株の買値",
            price,
            href,
            is_missing=micros is None and stored.segment is Segment.ROTATION,
        ),
    ]


def _earnings_row(stored: StoredInstrument, saved: date | None, today: date) -> InputRowView:
    href = f"/holdings/{quote(stored.ticker, safe='')}/earnings"
    if saved is not None and saved >= today:
        return InputRowView("earnings_date", "次の決算日", fmt.day_label(saved, today=today), href)
    line = None
    if saved is not None:
        line = f"{fmt.day_label(saved, today=today)}の決算は終わりました"
    return InputRowView("earnings_date", "次の決算日", NOT_YET, href, is_missing=True, line=line)


def _segment_row(stored: StoredInstrument) -> InputRowView:
    label = SEGMENT_LABEL[stored.segment]
    if stored.status is not InstrumentStatus.HOLDING:
        return InputRowView(
            "segment", "枠", f"{label}（想定）", edit_path(stored.id, EditPart.SEGMENT)
        )
    if stored.segment is Segment.CORE:
        return InputRowView("segment", "枠", label, None, line="この枠からは変えられません")
    return InputRowView("segment", "枠", label, f"/holdings/{quote(stored.ticker, safe='')}/segment")


def _thesis_row(stored: StoredInstrument, facts: InputFacts) -> InputRowView:
    needed = (
        stored.segment is Segment.MULTIBAGGER and stored.status is InstrumentStatus.HOLDING
    )
    return InputRowView(
        "thesis",
        "仮説",
        "あり" if facts.has_thesis else NOT_YET if needed else "なし",
        f"/holdings/{quote(stored.ticker, safe='')}/thesis",
        is_missing=needed and not facts.has_thesis,
        line=CANDIDATE_THESIS_TEXT
        if facts.has_candidate_thesis
        else "何が伸びるかと、見張る数字",
    )


def _memo_row(stored: StoredInstrument) -> InputRowView:
    texts = (stored.thesis, stored.hold_conditions, stored.review_conditions, stored.exit_reasons)
    count = sum(1 for text in texts if text)
    return InputRowView(
        "memo",
        "メモ",
        f"{count} つ" if count else "なし",
        edit_path(stored.id, EditPart.MEMO),
        line="買う理由と、持ち続ける・見直す・売る条件",
    )


def _records(stored: StoredInstrument) -> tuple[ActionView, ...]:
    base = f"/holdings/{quote(stored.ticker, safe='')}"
    if stored.status is InstrumentStatus.HOLDING:
        first = ActionView(
            f"{base}/sold", "売却の記録", "SBI で売った後に、日付と値段を残します", "sold"
        )
    else:
        first = ActionView(
            f"/settings/instruments/{stored.id}/hold",
            "購入の記録",
            "SBI で買った後に、日付と値段を残します",
            "check",
        )
    if stored.kind is SecurityKind.ETF:
        return (first,)
    return (
        first,
        ActionView(f"{base}/prompt", "AI の答え", "3 社の答えを貼ります", "paste"),
        ActionView(f"{base}/filings", "資料のメモ", "決算の資料を読んだ答えを残します", "note"),
    )


def build_input_page(
    stored: StoredInstrument,
    facts: InputFacts,
    *,
    today: date,
    segment_changed_on: date | None = None,
    sold_position: int | None = None,
    notice: str | None = None,
) -> InputPageView:
    """`segment_changed_on` は取り消せる枠の変更の日、`sold_position` は取り消せる売却の番号。"""
    rows = [] if stored.status is not InstrumentStatus.HOLDING else _entry_rows(stored)
    if asks_earnings(stored):
        rows.append(_earnings_row(stored, facts.earnings_date, today))
    rows.append(_segment_row(stored))
    if asks_thesis(stored):
        rows.append(_thesis_row(stored, facts))
    rows.append(_memo_row(stored))
    rows.append(
        InputRowView(
            "instrument",
            "銘柄の情報",
            _KIND_TEXT[stored.kind],
            edit_path(stored.id, EditPart.INSTRUMENT),
            line=stored.name,  # 会社名の全部（ほかの画面では、長い名前を 1 行で省略する）
        )
    )
    undos = []
    if segment_changed_on is not None:
        undos.append(
            UndoView(
                f"/holdings/{quote(stored.ticker, safe='')}/segment/undo",
                "枠の変更を取り消す",
                f"{fmt.day_label(segment_changed_on, today=today)}の変更を、元に戻します",
                (
                    ("position_no", str(stored.position_no)),
                    ("changed_on", segment_changed_on.isoformat()),
                ),
            )
        )
    if sold_position is not None:
        undos.append(
            UndoView(
                f"/settings/instruments/{stored.id}/undo-sold",
                "売却を取り消す",
                "直前の売却の記録を消して、戻します",
                (("position_no", str(sold_position)),),
            )
        )
    missing = missing_text(missing_inputs(stored, facts, today=today))
    return InputPageView(
        ticker=stored.ticker,
        name=stored.name,
        frame=FrameView(
            Tab.SETTINGS,
            stored.name,
            back_href=f"/holdings/{quote(stored.ticker, safe='')}",
            ticker=stored.ticker,
        ),
        line=missing or "押すと、その欄が開きます",
        is_missing=missing is not None,
        rows=tuple(rows),
        records=_records(stored),
        undos=tuple(undos),
        delete_path=f"/settings/instruments/{stored.id}/delete",
        saved_text=NOTICE_TEXTS.get(notice) if notice else None,
    )
