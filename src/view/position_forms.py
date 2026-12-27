"""保有銘柄の操作の画面（売却の記録・枠の変更・購入の記録）の検査と入力の型。

エラー文言はここが持つ（`instruments_form` と同じ）。状態に合わない操作の判定は
`src/storage/positions_repo.py`。
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

from src.analysis.segments import Segment
from src.analysis.signals import SignalKind
from src.domain.labels import (
    POSITION_TITLE,
    SEGMENT_LABEL,
    SIGNAL_KIND_LABEL,
    second_rotation_notice,
)
from src.domain.types import EntryPriceSource
from src.storage.instruments_repo import StoredInstrument
from src.storage.theses_repo import StoredThesis
from src.view import format as fmt
from src.view.inputs import input_path
from src.view.instruments_form import (
    ENTRY_DATE_FIELD,
    ENTRY_PRICE_FIELD,
    KIND_FIELD,
    NAME_FIELD,
    REASON_FIELD,
    SEGMENT_FIELD,
    SEGMENT_OPTIONS,
    TICKER_FIELD,
    InstrumentInput,
    SegmentOption,
    format_price,
    parse_date,
    parse_holding_form,
    parse_price,
    parse_reason,
)
from src.view.nav import FrameView, Tab

EXIT_DATE_FIELD = "exit_date"
EXIT_PRICE_FIELD = "exit_price"
SHOWN_PRICE_FIELD = "shown_price"
SIGNAL_FIELD = "signal_kind"
USE_CANDIDATE_THESIS_FIELD = "use_candidate_thesis"  # チェックが付いていれば "1"
NO_SIGNAL_LABEL = "合図とは別の理由"
# 「売却の記録」の画面の題の下の 1 文（注文はこのアプリではできない）
SOLD_NOTE = "売買は SBI 証券で行います。結果だけを残します"
HOLD_NOTE = "候補を保有銘柄に変えて、合図の判定を始めます"
# 売った理由の行に添える、選ぶとどうなるか
_SIGNAL_LINE = "この合図で売った、と残します"
_NO_SIGNAL_LINE = "合図と関係なく売った、と残します"


@dataclass(frozen=True)
class SoldInput:
    exit_date: date
    exit_price_micros: int | None
    exit_price_source: EntryPriceSource | None
    signal_kind: str | None


def _shown_price(raw: Mapping[str, str]) -> int | None:
    """画面を開いたときに売値の欄へ入れた値（マイクロ）。無いか読めなければ None。"""
    try:
        value = Decimal(raw.get(SHOWN_PRICE_FIELD, "")) * 1_000_000
    except InvalidOperation:
        return None
    return int(value) if value.is_finite() and value == int(value) else None


def parse_sold(
    raw: Mapping[str, str],
    *,
    entry_date: date | None,
    default_price_micros: int | None,
    open_kinds: Sequence[str],
    today: date,
) -> tuple[SoldInput | None, dict[str, str]]:
    """売値が初期値（最新の判定の終値）のままなら出どころは参考の終値、違えば約定。

    初期値は、画面を開いたときの値（隠した欄）で見る。開いている間に新しい終値が入っても、
    直していない値を約定として残さないため。欄が無ければ今の終値で見る。
    """
    errors: dict[str, str] = {}
    default_price_micros = _shown_price(raw) or default_price_micros
    exit_date = parse_date(
        raw.get(EXIT_DATE_FIELD, ""), today, errors, field=EXIT_DATE_FIELD, label="売った日"
    )
    if exit_date is None and EXIT_DATE_FIELD not in errors:
        errors[EXIT_DATE_FIELD] = "売った日を入れてください"
    if exit_date is not None and entry_date is not None and exit_date < entry_date:
        errors[EXIT_DATE_FIELD] = f"売った日は買った日（{fmt.full_day(entry_date)}）以降にしてください"
    price = parse_price(
        raw.get(EXIT_PRICE_FIELD, ""), default_price_micros, errors, field=EXIT_PRICE_FIELD
    )
    kind = raw.get(SIGNAL_FIELD, "") or None
    if kind is not None and kind not in open_kinds:
        errors[SIGNAL_FIELD] = "売った理由を選び直してください"
    if errors or exit_date is None:
        return None, errors
    source: EntryPriceSource | None = None
    if price is not None:
        source = (
            EntryPriceSource.CLOSE_REFERENCE
            if price == default_price_micros
            else EntryPriceSource.FILL
        )
    return SoldInput(exit_date, price, source, kind), errors


def parse_segment_change(
    raw: Mapping[str, str], *, allowed: Sequence[Segment]
) -> tuple[tuple[Segment, str] | None, dict[str, str]]:
    """（後の枠, 理由）。理由は必須（200 字まで）。"""
    errors: dict[str, str] = {}
    value = raw.get(SEGMENT_FIELD, "")
    segment = next((s for s in allowed if s.value == value), None)
    if segment is None:
        errors[SEGMENT_FIELD] = "新しい枠を選んでください"
    reason = parse_reason(raw.get(REASON_FIELD, ""), errors)
    if reason is None and REASON_FIELD not in errors:
        errors[REASON_FIELD] = "理由を入れてください"
    if segment is None or reason is None:
        return None, errors
    return (segment, reason), errors


def parse_hold(
    raw: Mapping[str, str], stored: StoredInstrument, *, today: date | None = None
) -> tuple[InstrumentInput | None, dict[str, str]]:
    """登録の画面と同じ検査（枠・買った日・買値）。銘柄の欄は保存してある値を使う。"""
    values = {
        key: raw.get(key, "")
        for key in (SEGMENT_FIELD, ENTRY_DATE_FIELD, ENTRY_PRICE_FIELD)
    }
    values[TICKER_FIELD] = stored.ticker
    values[NAME_FIELD] = stored.name
    values[KIND_FIELD] = stored.kind.value
    return parse_holding_form(values, today=today)


@dataclass(frozen=True)
class _PositionView:
    """3 つの画面に共通の値。`blocked` があれば、欄を出さずにその文と行き先だけを出す。"""

    frame: FrameView
    title: str
    ticker: str
    name: str
    action: str
    cancel_path: str
    blocked: str | None = None
    back_label: str = "戻る"
    errors: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class SoldView(_PositionView):
    note: str = SOLD_NOTE
    date_value: str = ""
    date_min: str = ""
    date_max: str = ""
    price_value: str = ""
    price_help: str = ""
    shown_price: str = ""  # 開いたときの初期値（隠した欄。直していないかを見分ける）
    signal_value: str = ""
    signal_options: tuple[tuple[str, str, str], ...] = ()  # 値・名前・選ぶとどうなるか


@dataclass(frozen=True)
class SegmentView(_PositionView):
    intro: str = ""
    options: tuple[SegmentOption, ...] = ()
    segment_value: str = ""
    reason_value: str = ""
    notice: str | None = None
    # 候補の時の仮説の「何が伸びるか」と基準の決算期。無ければ None
    candidate_thesis: tuple[str, str] | None = None
    use_candidate_thesis: bool = False
    thesis_path: str | None = None  # 「仮説を作る」の行き先。出さないときは None


@dataclass(frozen=True)
class HoldView(_PositionView):
    options: tuple[SegmentOption, ...] = SEGMENT_OPTIONS
    segment_value: str = ""
    entry_date_value: str = ""
    entry_price_value: str = ""
    notice: str | None = None
    intro: str = HOLD_NOTE


def _frame(stored: StoredInstrument, back_href: str) -> FrameView:
    """上の行は記号と会社の名前。画面の題は本文の大きな題が持つ。どれも「入力」のタブの画面。"""
    return FrameView(Tab.SETTINGS, stored.name, back_href=back_href, ticker=stored.ticker)


def build_sold_view(
    stored: StoredInstrument,
    *,
    open_kinds: Sequence[str],
    default_date: date | None,
    default_price_micros: int | None,
    today: date,
    raw: Mapping[str, str] | None = None,
    errors: Mapping[str, str] | None = None,
) -> SoldView:
    """`raw` があれば（送り直し）その値、無ければ初期値を入れる。"""
    default_price = "" if default_price_micros is None else format_price(default_price_micros)
    values = raw if raw is not None else {
        EXIT_DATE_FIELD: "" if default_date is None else default_date.isoformat(),
        EXIT_PRICE_FIELD: default_price,
        SHOWN_PRICE_FIELD: default_price,
    }
    kinds = dict.fromkeys(open_kinds)  # 同じ種別は 1 つにする
    price_help = (
        "SBI で売れた値段を入れます"
        if default_date is None or not default_price
        else f"{fmt.month_day(default_date)}の終値です。SBI の値段に直してください"
    )
    return SoldView(
        frame=_frame(stored, input_path(stored.ticker)),
        title=POSITION_TITLE["sold"],
        ticker=stored.ticker,
        name=stored.name,
        action=f"/holdings/{stored.ticker}/sold",
        cancel_path=input_path(stored.ticker),
        errors=dict(errors or {}),
        date_value=values.get(EXIT_DATE_FIELD, ""),
        date_min="" if stored.entry_date is None else stored.entry_date.isoformat(),
        date_max=today.isoformat(),
        price_value=values.get(EXIT_PRICE_FIELD, ""),
        price_help=price_help,
        shown_price=values.get(SHOWN_PRICE_FIELD, ""),
        signal_value=values.get(SIGNAL_FIELD, ""),
        signal_options=(
            ("", NO_SIGNAL_LABEL, _NO_SIGNAL_LINE),
            *((kind, SIGNAL_KIND_LABEL[SignalKind(kind)], _SIGNAL_LINE) for kind in kinds),
        ),
    )


def build_segment_view(
    stored: StoredInstrument,
    *,
    allowed: Sequence[Segment],
    other_rotation: int,
    blocked: str | None = None,
    back: tuple[str, str] | None = None,
    raw: Mapping[str, str] | None = None,
    errors: Mapping[str, str] | None = None,
    needs_thesis: bool = False,
    candidate_thesis: StoredThesis | None = None,
) -> SegmentView:
    """`back` は（行き先, 文字）。`other_rotation` はこの銘柄を除いた rotation の保有の数。

    `needs_thesis` は、multibagger を選べて今の保有の仮説が無いとき。
    """
    values = raw or {}
    path, label = back if back is not None else (input_path(stored.ticker), "戻る")
    return SegmentView(
        frame=_frame(stored, input_path(stored.ticker)),
        title=POSITION_TITLE["segment"],
        ticker=stored.ticker,
        name=stored.name,
        action=f"/holdings/{stored.ticker}/segment",
        cancel_path=path,
        back_label=label,
        blocked=blocked,
        errors=dict(errors or {}),
        intro=f"今の枠は {SEGMENT_LABEL[stored.segment]} です",
        options=tuple(o for o in SEGMENT_OPTIONS if Segment(o.value) in allowed),
        segment_value=values.get(SEGMENT_FIELD, ""),
        reason_value=values.get(REASON_FIELD, ""),
        notice=(
            second_rotation_notice(other_rotation) if Segment.ROTATION in allowed else None
        ),
        candidate_thesis=(
            (candidate_thesis.what_grows, candidate_thesis.basis_period_end.isoformat())
            if needs_thesis and candidate_thesis is not None
            else None
        ),
        use_candidate_thesis=values.get(USE_CANDIDATE_THESIS_FIELD) == "1",
        thesis_path=(
            f"/holdings/{stored.ticker}/thesis"
            if needs_thesis and candidate_thesis is None
            else None
        ),
    )


def build_hold_view(
    stored: StoredInstrument,
    *,
    other_rotation: int,
    raw: Mapping[str, str] | None = None,
    errors: Mapping[str, str] | None = None,
) -> HoldView:
    values = raw if raw is not None else {SEGMENT_FIELD: stored.segment.value}
    cancel_path = input_path(stored.ticker)
    return HoldView(
        frame=_frame(stored, cancel_path),
        title=POSITION_TITLE["hold"],
        ticker=stored.ticker,
        name=stored.name,
        action=f"/settings/instruments/{stored.id}/hold",
        cancel_path=cancel_path,
        errors=dict(errors or {}),
        segment_value=values.get(SEGMENT_FIELD, ""),
        entry_date_value=values.get(ENTRY_DATE_FIELD, ""),
        entry_price_value=values.get(ENTRY_PRICE_FIELD, ""),
        notice=second_rotation_notice(other_rotation),
    )


def build_blocked_view(
    stored: StoredInstrument, *, kind: str, message: str, back: str
) -> _PositionView:
    """取り消せないときの画面（欄なし）。`kind` は `POSITION_TITLE` の鍵。"""
    return _PositionView(
        frame=_frame(stored, back),
        title=POSITION_TITLE[kind],
        ticker=stored.ticker,
        name=stored.name,
        action="",
        cancel_path=back,
        blocked=message,
    )
