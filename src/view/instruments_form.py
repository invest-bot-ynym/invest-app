"""銘柄登録フォームの解析と検証。文字列 → 値への変換はここだけ。

検証ルールは instruments 仕様 4章の確定値。エラー文言も View 層のここが持つ
（テンプレート直書きだと分岐ごと検証できない——BROKEN 混入事故の教訓）。
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from src.analysis.segments import Segment
from src.domain.clock import today_jst
from src.domain.labels import ENTRY_PRICE_SOURCE_LABEL, SEGMENT_LABEL
from src.domain.types import EntryPriceSource, SecurityKind
from src.storage.instruments_repo import StoredInstrument
from src.view.nav import build_nav
from src.view.sections import NavItem

TICKER_FIELD = "ticker"
NAME_FIELD = "name"
KIND_FIELD = "kind"
SEGMENT_FIELD = "segment"
ENTRY_DATE_FIELD = "entry_date"
ENTRY_PRICE_FIELD = "entry_price"
REASON_FIELD = "reason"
THESIS_FIELD = "thesis"
HOLD_FIELD = "hold_conditions"
REVIEW_FIELD = "review_conditions"
EXIT_FIELD = "exit_reasons"

_TICKER_RE = re.compile(r"^[A-Z0-9.]{1,10}$")
_NAME_MAX = 100
_REASON_MAX = 200
_NOTE_MAX = 2000

# 1 ドル = 1,000,000 マイクロ（`entry_price_micros` の単位）
_MICROS = 1_000_000
_MICROS_DECIMAL = Decimal(_MICROS)
_ENTRY_PRICE_MAX = Decimal("1000000")
_ENTRY_PRICE_MAX_SCALE = 4  # SBI の米国株の約定は小数 4 桁まで。4 桁ならマイクロに誤差なく入る
_ENTRY_DATE_MIN = date(1990, 1, 1)

# ⚠ どちらも ASCII だけを通す。`Decimal("１２３")` や `date.fromisoformat("20261219")` は
# 全角の数字や別の書き方を黙って読んでしまい、入力の揺れが保存まで届くため。
_ENTRY_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}", re.ASCII)
_ENTRY_PRICE_RE = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)", re.ASCII)
_GROUPED_RE = re.compile(r"[+-]?\d{1,3}(?:,\d{3})+(?:\.\d*)?", re.ASCII)

_DATE_REQUIRED = "買った日を入れてください"
_SEGMENT_LOCKED = "持っている銘柄の枠は、この画面では変えられません"
_PRICE_NOT_NUMBER = "数値で入力してください"
_PRICE_NOT_HALFWIDTH = "半角の数字で入力してください"
_PRICE_COMMA = "カンマの位置を確かめてください（小数点は . です）"
_PRICE_ZERO = "0 より大きい金額を入力してください"
_PRICE_MAX = "1,000,000 未満で入力してください"
_PRICE_SCALE = "小数は4桁までです"


@dataclass(frozen=True)
class InstrumentInput:
    """検証を通ったフォーム入力。status は呼び出し側（ルート）が決める。"""

    ticker: str
    name: str
    kind: SecurityKind
    segment: Segment
    # 買った日・1 株の買値（マイクロ単位の整数）・買値の出どころ。候補フォームでは 3 つとも None
    entry_date: date | None = None
    entry_price_micros: int | None = None
    entry_price_source: EntryPriceSource | None = None
    # 区分を変えた理由。任意入力なので空を許す（設計書 2章）
    reason: str | None = None
    # 投資理由・継続条件・見直し条件・売却理由（自由文・任意。4a）
    thesis: str | None = None
    hold_conditions: str | None = None
    review_conditions: str | None = None
    exit_reasons: str | None = None

    @property
    def entry_price(self) -> Decimal | None:
        """リポジトリへ渡すドルの値（マイクロの整数からの正確な換算）。"""
        if self.entry_price_micros is None:
            return None
        return Decimal(self.entry_price_micros) / _MICROS_DECIMAL


def _parse_ticker(raw_value: str, errors: dict[str, str]) -> str | None:
    text = raw_value.strip().upper()
    if not text:
        errors[TICKER_FIELD] = "ティッカーを入力してください"
        return None
    if not _TICKER_RE.match(text):
        errors[TICKER_FIELD] = "ティッカーは半角英数字とピリオド、10文字以内です"
        return None
    return text


def _parse_name(raw_value: str, errors: dict[str, str]) -> str | None:
    text = raw_value.strip()
    if not text:
        errors[NAME_FIELD] = "銘柄名を入力してください"
        return None
    if len(text) > _NAME_MAX:
        errors[NAME_FIELD] = "銘柄名は100文字以内です"
        return None
    return text


def _parse_kind(raw_value: str, errors: dict[str, str]) -> SecurityKind | None:
    try:
        return SecurityKind(raw_value)
    except ValueError:
        errors[KIND_FIELD] = "種別を選んでください"
        return None


def _parse_segment(
    raw_value: str | None, locked: Segment | None, errors: dict[str, str]
) -> Segment | None:
    """枠。`locked`（保有の今の枠）があれば、送られないか同じ値のときだけ通す。

    違う値は黙って捨てずに誤りにする（保有の枠は専用の操作で付け替える）。
    """
    if locked is not None:
        if raw_value is not None and raw_value != locked.value:
            errors[SEGMENT_FIELD] = _SEGMENT_LOCKED
            return None
        return locked
    try:
        return Segment(raw_value or "")
    except ValueError:
        errors[SEGMENT_FIELD] = "枠を選んでください"
        return None


def parse_reason(raw_value: str, errors: dict[str, str]) -> str | None:
    """任意入力。空白だけなら「書かなかった」と同じに扱う。

    長さだけは見る。青天井にすると一覧が読めなくなるため。

    ⚠ 数えるのは改行を LF へ揃えたあと（設計 10-2）。CRLF のまま数えると
    改行1つが2文字になり、**同じ本文がブラウザの送る改行の種類で
    通ったり弾かれたりする**。
    ⚠ 数え方の正本はここ（`strip()` 後の Python `len()` ＝ Unicode コードポイント数）。
    HTML の `maxlength` は UTF-16 コード単位なので絵文字などで境界がずれる。
    あちらは打ち間違いを減らす補助と割り切る。
    """
    text = raw_value.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return None
    if len(text) > _REASON_MAX:
        errors[REASON_FIELD] = f"{_REASON_MAX} 文字以内で入力してください"
        return None
    return text


def _parse_note(raw_value: str, field: str, errors: dict[str, str]) -> str | None:
    """投資理由・継続条件・見直し条件・売却理由の4欄共通の解析（4a）。

    `parse_reason` と同じ数え方（改行を LF へ揃えたあと `strip()` して
    Unicode コードポイント数で数える）。上限だけが違う（`_NOTE_MAX`）。
    `maxlength` を付けない理由も `parse_reason` と同じ。
    """
    text = raw_value.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return None
    if len(text) > _NOTE_MAX:
        errors[field] = f"{_NOTE_MAX} 文字以内で入力してください"
        return None
    return text


def parse_date(
    raw_value: str, today: date, errors: dict[str, str], *, field: str, label: str
) -> date | None:
    """日付の欄。空欄は None（正常。必須かどうかは呼び出し側が決める）。

    `<input type="date">` が送る `YYYY-MM-DD` だけを読む。`1990-01-01` 以降・今日以前。
    `label` は誤りの文の主語（「買った日」「売った日」）。
    """
    text = raw_value.strip()
    if not text:
        return None
    format_error = f"{label}を YYYY-MM-DD の形で入力してください"
    if _ENTRY_DATE_RE.fullmatch(text) is None:
        errors[field] = format_error
        return None
    try:
        value = date(int(text[0:4]), int(text[5:7]), int(text[8:10]))
    except ValueError:  # 2026-02-30・2026-13-01・0000-01-01 など
        errors[field] = format_error
        return None
    if value < _ENTRY_DATE_MIN:
        errors[field] = f"{label}は {_ENTRY_DATE_MIN.isoformat()} 以降にしてください"
        return None
    if value > today:
        errors[field] = f"{label}は今日以前にしてください"
        return None
    return value


def parse_price(
    raw_value: str,
    unchanged_micros: int | None,
    errors: dict[str, str],
    *,
    field: str = ENTRY_PRICE_FIELD,
) -> int | None:
    """1 株の値（ドル）をマイクロの整数にする。空欄は None（正常）。

    `0` より大きく `1,000,000` 未満・小数 4 桁まで。3 桁ごとの桁区切りのカンマは外して読む。
    ほかの位置のカンマは拒む（小数点の打ち間違いの `171,50` を 17,150 ドルにしない）。
    `unchanged_micros` は編集で今保存されている買値。同じ値のまま送られたときは、
    4 桁より細かい値（参考値）でも拒まずに通す（触らない欄が保存を止めないように）。
    """
    entered = raw_value.strip()
    if not entered:
        return None
    if "," in entered and _GROUPED_RE.fullmatch(entered) is None:
        errors[field] = _PRICE_COMMA if entered.isascii() else _PRICE_NOT_HALFWIDTH
        return None
    text = entered.replace(",", "")
    if _ENTRY_PRICE_RE.fullmatch(text) is None:
        errors[field] = (
            _PRICE_NOT_NUMBER if text.isascii() else _PRICE_NOT_HALFWIDTH
        )
        return None
    value = Decimal(text)
    if value <= 0:
        errors[field] = _PRICE_ZERO
        return None
    if value >= _ENTRY_PRICE_MAX:
        errors[field] = _PRICE_MAX
        return None
    if unchanged_micros is not None and value * _MICROS_DECIMAL == unchanged_micros:
        return unchanged_micros
    # 正規表現を通した有限の値なので exponent は必ず int（型チェッカーは追えないので明示する）
    if -int(value.as_tuple().exponent) > _ENTRY_PRICE_MAX_SCALE:
        errors[field] = _PRICE_SCALE
        return None
    return int(value * _MICROS_DECIMAL)


@dataclass(frozen=True)
class _CommonFields:
    """共通欄がすべて検証を通ったときの値。

    ⚠ 個々の欄を `X | None` のまま返すと、呼び出し側が `if errors: return` で
    早期離脱しても型の上では None が残る（「errors が空なら値が揃っている」
    という関係は型で表せない）。**揃ったときだけ生まれる型**にして表す。
    """

    ticker: str
    name: str
    kind: SecurityKind
    segment: Segment
    reason: str | None
    thesis: str | None
    hold_conditions: str | None
    review_conditions: str | None
    exit_reasons: str | None


def _parse_common(
    raw: Mapping[str, str], errors: dict[str, str], *, locked: Segment | None = None
) -> _CommonFields | None:
    """共通欄を解析する。1つでも欠ければ None を返す（errors に理由が入る）。"""
    ticker = _parse_ticker(raw.get(TICKER_FIELD, ""), errors)
    name = _parse_name(raw.get(NAME_FIELD, ""), errors)
    kind = _parse_kind(raw.get(KIND_FIELD, ""), errors)
    segment = _parse_segment(raw.get(SEGMENT_FIELD), locked, errors)
    # 枠を変えられない保有の編集には理由の欄が無い（開いたままの古い画面から届いても読まない）
    reason = None if locked is not None else parse_reason(raw.get(REASON_FIELD, ""), errors)
    thesis = _parse_note(raw.get(THESIS_FIELD, ""), THESIS_FIELD, errors)
    hold_conditions = _parse_note(raw.get(HOLD_FIELD, ""), HOLD_FIELD, errors)
    review_conditions = _parse_note(raw.get(REVIEW_FIELD, ""), REVIEW_FIELD, errors)
    exit_reasons = _parse_note(raw.get(EXIT_FIELD, ""), EXIT_FIELD, errors)
    if ticker is None or name is None or kind is None or segment is None:
        return None
    return _CommonFields(
        ticker=ticker,
        name=name,
        kind=kind,
        segment=segment,
        reason=reason,
        thesis=thesis,
        hold_conditions=hold_conditions,
        review_conditions=review_conditions,
        exit_reasons=exit_reasons,
    )


def _check_entry_required(
    segment: Segment | None,
    entry_date: date | None,
    existing: StoredInstrument | None,
    errors: dict[str, str],
) -> None:
    """枠ごとの必須。値が入っていて誤りだった欄には重ねて言わない。

    新規の rotation・multibagger は買った日が要る。core と、編集（移行した銘柄は空のことがある）は任意。
    買値はどの枠でも任意（空なら、後で買った日の終値を参考値として入れる）。
    """
    if segment in (None, Segment.CORE) or existing is not None:
        return
    if entry_date is None and ENTRY_DATE_FIELD not in errors:
        errors[ENTRY_DATE_FIELD] = _DATE_REQUIRED


def _entry_price_source(
    entry_price_micros: int | None, existing: StoredInstrument | None
) -> EntryPriceSource | None:
    """買値を変えたら約定、変えなければ今の出どころのまま（判断 5）。"""
    if entry_price_micros is None:
        return None
    if (
        existing is not None
        and existing.entry_price_micros == entry_price_micros
        and existing.entry_price_source is not None
    ):
        return existing.entry_price_source
    return EntryPriceSource.FILL


def parse_holding_form(
    raw: Mapping[str, str],
    *,
    existing: StoredInstrument | None = None,
    today: date | None = None,
) -> tuple[InstrumentInput | None, dict[str, str]]:
    """保有フォーム。買った日は枠ごとに必須かどうかが違う。

    `existing` は編集のときの今の保存値（新規は None）。移行した銘柄は買った日が空のこと
    があるので、編集では必須にしない。枠は変えられない。`today` は試験で時計を固定するための引数。
    """
    errors: dict[str, str] = {}
    common = _parse_common(
        raw, errors, locked=existing.segment if existing is not None else None
    )
    entry_date = parse_date(
        raw.get(ENTRY_DATE_FIELD, ""),
        today or today_jst(),
        errors,
        field=ENTRY_DATE_FIELD,
        label="買った日",
    )
    entry_price_micros = parse_price(
        raw.get(ENTRY_PRICE_FIELD, ""),
        existing.entry_price_micros if existing is not None else None,
        errors,
    )
    _check_entry_required(
        common.segment if common is not None else None, entry_date, existing, errors
    )
    if errors or common is None:
        return None, errors
    return (
        InstrumentInput(
            ticker=common.ticker,
            name=common.name,
            kind=common.kind,
            segment=common.segment,
            entry_date=entry_date,
            entry_price_micros=entry_price_micros,
            entry_price_source=_entry_price_source(entry_price_micros, existing),
            reason=common.reason,
            thesis=common.thesis,
            hold_conditions=common.hold_conditions,
            review_conditions=common.review_conditions,
            exit_reasons=common.exit_reasons,
        ),
        errors,
    )


def parse_candidate_form(
    raw: Mapping[str, str],
) -> tuple[InstrumentInput | None, dict[str, str]]:
    """候補フォーム。買った日・買値の欄は無い（仕様 3-2）。"""
    errors: dict[str, str] = {}
    common = _parse_common(raw, errors)
    if errors or common is None:
        return None, errors
    return (
        InstrumentInput(
            ticker=common.ticker,
            name=common.name,
            kind=common.kind,
            segment=common.segment,
            reason=common.reason,
            thesis=common.thesis,
            hold_conditions=common.hold_conditions,
            review_conditions=common.review_conditions,
            exit_reasons=common.exit_reasons,
        ),
        errors,
    )


@dataclass(frozen=True)
class SegmentOption:
    """枠の radio の選択肢1件。"""

    value: str
    label: str


SEGMENT_OPTIONS: tuple[SegmentOption, ...] = tuple(
    SegmentOption(value=segment.value, label=label) for segment, label in SEGMENT_LABEL.items()
)


# 買った日・買値の補足（買った日は登録だけ必須。買値はどちらも任意）
ENTRY_DATE_NOTE_NEW = "乗換戦略と育成戦略では必須。長期保有は空でも保存できます"
ENTRY_DATE_NOTE_EDIT = "空のままでも保存できます（乗換戦略と育成戦略は、分かれば入れてください）"
ENTRY_PRICE_NOTE = "空でも保存できます。小数は4桁まで。SBI 証券の約定の値を入れます"


@dataclass(frozen=True)
class InstrumentFormView:
    """登録・編集フォーム1枚分。値は文字列のまま持つ（再表示で入力を保持）。"""

    nav: tuple[NavItem, ...]
    title: str
    action: str
    show_entry: bool
    segment_legend: str
    ticker_value: str = ""
    name_value: str = ""
    kind_value: str = ""
    segment_value: str = ""
    segment_options: tuple[SegmentOption, ...] = SEGMENT_OPTIONS
    # 保有の編集では枠を選ばせず、今の枠を文字で出す。それ以外は None
    locked_segment_text: str | None = None
    entry_date_value: str = ""
    entry_price_value: str = ""
    # 買値の出どころの表示名。約定でない（参考の）ときだけ入れる。約定・買値なしは None
    entry_source_label: str | None = None
    reason_value: str = ""
    # 投資理由・継続条件・見直し条件・売却理由（自由文・任意。4a）。
    # reason と違い新規登録でも常に出す
    thesis_value: str = ""
    hold_value: str = ""
    review_value: str = ""
    exit_value: str = ""
    # 理由欄は編集のときだけ出す。新規登録は「変更」ではない（設計書 3-2）
    show_reason: bool = False
    errors: Mapping[str, str] = field(default_factory=dict)
    delete_path: str | None = None
    # 持っている銘柄の操作への行き先（編集の画面だけ）。保有は sold・segment、候補は hold
    sold_path: str | None = None
    segment_path: str | None = None
    hold_path: str | None = None
    # 取り消せる売却があるときの（送り先, 売買の番号）
    undo_sold: tuple[str, int] | None = None
    # 乗換戦略の保有が既にあるときの知らせ（拒まない）
    rotation_notice: str | None = None
    # 買った日の補足。登録と編集で必須の当て方が違うので文も分ける
    entry_date_note: str = ENTRY_DATE_NOTE_NEW
    entry_price_note: str = ENTRY_PRICE_NOTE


def build_instrument_form(
    *,
    title: str,
    action: str,
    show_entry: bool,
    segment_legend: str,
    values: Mapping[str, str],
    locked_segment: Segment | None = None,
    errors: Mapping[str, str] | None = None,
    delete_path: str | None = None,
    current_path: str = "/settings",
    show_reason: bool = False,
    entry_price_source: EntryPriceSource | None = None,
    sold_path: str | None = None,
    segment_path: str | None = None,
    hold_path: str | None = None,
    undo_sold: tuple[str, int] | None = None,
    rotation_notice: str | None = None,
) -> InstrumentFormView:
    """GET（values=現在値 or 空）と POST 再表示（values=生入力）の両方を担う。

    `entry_price_source` は編集のときの今の出どころ（新規は None）。約定でなければ表示名を添える。
    """
    return InstrumentFormView(
        nav=build_nav(current_path),
        title=title,
        action=action,
        show_entry=show_entry,
        segment_legend=segment_legend,
        ticker_value=values.get(TICKER_FIELD, ""),
        name_value=values.get(NAME_FIELD, ""),
        kind_value=values.get(KIND_FIELD, ""),
        segment_value=values.get(SEGMENT_FIELD, ""),
        locked_segment_text=(
            SEGMENT_LABEL[locked_segment] if locked_segment is not None else None
        ),
        entry_date_value=values.get(ENTRY_DATE_FIELD, ""),
        entry_price_value=values.get(ENTRY_PRICE_FIELD, ""),
        entry_source_label=(
            ENTRY_PRICE_SOURCE_LABEL[entry_price_source]
            if entry_price_source not in (None, EntryPriceSource.FILL)
            else None
        ),
        reason_value=values.get(REASON_FIELD, ""),
        thesis_value=values.get(THESIS_FIELD, ""),
        hold_value=values.get(HOLD_FIELD, ""),
        review_value=values.get(REVIEW_FIELD, ""),
        exit_value=values.get(EXIT_FIELD, ""),
        # 理由は枠の変更にだけ付く。枠を変えられない保有の編集では、書いても残らないので欄を出さない
        show_reason=show_reason and locked_segment is None,
        errors=dict(errors) if errors else {},
        delete_path=delete_path,
        sold_path=sold_path,
        segment_path=segment_path,
        hold_path=hold_path,
        undo_sold=undo_sold,
        rotation_notice=rotation_notice,
        # show_reason は編集のときだけ真（上の show_reason のコメント）
        entry_date_note=ENTRY_DATE_NOTE_EDIT if show_reason else ENTRY_DATE_NOTE_NEW,
    )


def _format_entry_price(micros: int) -> str:
    """1 株の値の欄のプリフィル。普通は小数 2 桁（100.50）、細かい値は丸めずにそのまま（123.4567）。

    ⚠ 丸めると、保存のたびに買値が黙って変わる。
    """
    value = Decimal(micros) / _MICROS_DECIMAL
    two_places = value.quantize(Decimal("0.01"))
    if two_places == value:
        return f"{two_places:.2f}"
    return format(value.normalize(), "f")


format_price = _format_entry_price  # 操作の画面（売値の初期値）でも使う


def values_from_stored(stored: StoredInstrument) -> dict[str, str]:
    """編集 GET のプリフィル。$ や , は付けない（フォームは素の数値）。"""
    return {
        TICKER_FIELD: stored.ticker,
        NAME_FIELD: stored.name,
        KIND_FIELD: stored.kind.value,
        SEGMENT_FIELD: stored.segment.value,
        ENTRY_DATE_FIELD: (
            stored.entry_date.isoformat() if stored.entry_date is not None else ""
        ),
        ENTRY_PRICE_FIELD: (
            _format_entry_price(stored.entry_price_micros)
            if stored.entry_price_micros is not None
            else ""
        ),
        THESIS_FIELD: stored.thesis if stored.thesis is not None else "",
        HOLD_FIELD: stored.hold_conditions if stored.hold_conditions is not None else "",
        REVIEW_FIELD: (
            stored.review_conditions if stored.review_conditions is not None else ""
        ),
        EXIT_FIELD: stored.exit_reasons if stored.exit_reasons is not None else "",
    }


@dataclass(frozen=True)
class DeleteConfirmView:
    """削除確認ページ（instruments 仕様 3-4）。JS の confirm の代わり。"""

    nav: tuple[NavItem, ...]
    ticker: str
    name: str
    action: str
    cancel_path: str
