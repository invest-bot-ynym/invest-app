"""銘柄登録フォームの解析と検証。文字列 → 値への変換はここだけ。

検証ルールは instruments 仕様 4章の確定値。エラー文言も View 層のここが持つ
（テンプレート直書きだと分岐ごと検証できない——BROKEN 混入事故の教訓）。
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from src.domain.clock import today_jst
from src.domain.labels import ENTRY_PRICE_SOURCE_LABEL, STRATEGY_LABEL
from src.domain.types import (
    Classification,
    EntryPriceSource,
    SatelliteStrategy,
    SecurityKind,
)
from src.storage.instruments_repo import StoredInstrument
from src.view.nav import build_nav
from src.view.sections import NavItem

TICKER_FIELD = "ticker"
NAME_FIELD = "name"
KIND_FIELD = "kind"
CLASSIFICATION_FIELD = "classification"
STRATEGY_FIELD = "strategy"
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

_DATE_REQUIRED = "買った日を入れてください"
_DATE_FORMAT = "買った日を YYYY-MM-DD の形で入力してください"
_DATE_FUTURE = "買った日は今日以前にしてください"
_DATE_OLD = f"買った日は {_ENTRY_DATE_MIN.isoformat()} 以降にしてください"
_PRICE_REQUIRED = "1株の買値を入れてください"
_PRICE_NOT_NUMBER = "数値で入力してください"
_PRICE_NOT_HALFWIDTH = "半角の数字で入力してください"
_PRICE_ZERO = "0 より大きい金額を入力してください"
_PRICE_MAX = "1,000,000 未満で入力してください"
_PRICE_SCALE = "小数は4桁までです"


@dataclass(frozen=True)
class InstrumentInput:
    """検証を通ったフォーム入力。status は呼び出し側（ルート）が決める。"""

    ticker: str
    name: str
    kind: SecurityKind
    classification: Classification
    strategy: SatelliteStrategy | None = None
    # 買った日・1 株の買値（マイクロ単位の整数）・買値の出どころ。候補フォームでは 3 つとも None
    entry_date: date | None = None
    entry_price_micros: int | None = None
    entry_price_source: EntryPriceSource | None = None
    # 区分・戦略を変えた理由。任意入力なので空を許す（設計書 2章）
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


def _parse_classification(
    raw_value: str, errors: dict[str, str]
) -> Classification | None:
    try:
        return Classification(raw_value)
    except ValueError:
        errors[CLASSIFICATION_FIELD] = "分類を選んでください"
        return None


def _parse_strategy(
    raw_value: str,
    classification: Classification | None,
    errors: dict[str, str],
) -> SatelliteStrategy | None:
    """コアなら送られた値にかかわらず None（サーバ側はフォームの見た目に依存しない。設計書 6-5）。"""
    if classification is not Classification.SATELLITE:
        return None
    try:
        return SatelliteStrategy(raw_value)
    except ValueError:
        errors[STRATEGY_FIELD] = "戦略を選んでください"
        return None


def _parse_reason(raw_value: str, errors: dict[str, str]) -> str | None:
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

    `_parse_reason` と同じ数え方（改行を LF へ揃えたあと `strip()` して
    Unicode コードポイント数で数える）。上限だけが違う（`_NOTE_MAX`）。
    `maxlength` を付けない理由も `_parse_reason` と同じ。
    """
    text = raw_value.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return None
    if len(text) > _NOTE_MAX:
        errors[field] = f"{_NOTE_MAX} 文字以内で入力してください"
        return None
    return text


def _parse_entry_date(
    raw_value: str, today: date, errors: dict[str, str]
) -> date | None:
    """買った日。空欄は None（正常。必須かどうかは呼び出し側が戦略で決める）。

    `<input type="date">` が送る `YYYY-MM-DD` だけを読む。`1990-01-01` 以降・今日以前。
    """
    text = raw_value.strip()
    if not text:
        return None
    if _ENTRY_DATE_RE.fullmatch(text) is None:
        errors[ENTRY_DATE_FIELD] = _DATE_FORMAT
        return None
    try:
        value = date(int(text[0:4]), int(text[5:7]), int(text[8:10]))
    except ValueError:  # 2026-02-30・2026-13-01・0000-01-01 など
        errors[ENTRY_DATE_FIELD] = _DATE_FORMAT
        return None
    if value < _ENTRY_DATE_MIN:
        errors[ENTRY_DATE_FIELD] = _DATE_OLD
        return None
    if value > today:
        errors[ENTRY_DATE_FIELD] = _DATE_FUTURE
        return None
    return value


def _parse_entry_price(
    raw_value: str, unchanged_micros: int | None, errors: dict[str, str]
) -> int | None:
    """1 株の買値（ドル）をマイクロの整数にする。空欄は None（正常）。

    `0` より大きく `1,000,000` 未満・小数 4 桁まで。桁区切りのカンマは外して読む。
    `unchanged_micros` は編集で今保存されている買値。同じ値のまま送られたときは、
    4 桁より細かい値（参考値）でも拒まずに通す（触らない欄が保存を止めないように）。
    """
    text = raw_value.strip().replace(",", "")
    if not text:
        return None
    if _ENTRY_PRICE_RE.fullmatch(text) is None:
        errors[ENTRY_PRICE_FIELD] = (
            _PRICE_NOT_NUMBER if text.isascii() else _PRICE_NOT_HALFWIDTH
        )
        return None
    value = Decimal(text)
    if value <= 0:
        errors[ENTRY_PRICE_FIELD] = _PRICE_ZERO
        return None
    if value >= _ENTRY_PRICE_MAX:
        errors[ENTRY_PRICE_FIELD] = _PRICE_MAX
        return None
    if unchanged_micros is not None and value * _MICROS_DECIMAL == unchanged_micros:
        return unchanged_micros
    # 正規表現を通した有限の値なので exponent は必ず int（型チェッカーは追えないので明示する）
    if -int(value.as_tuple().exponent) > _ENTRY_PRICE_MAX_SCALE:
        errors[ENTRY_PRICE_FIELD] = _PRICE_SCALE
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
    classification: Classification
    # strategy は None が正常（コアは戦略を持たない）
    strategy: SatelliteStrategy | None
    reason: str | None
    thesis: str | None
    hold_conditions: str | None
    review_conditions: str | None
    exit_reasons: str | None


def _parse_common(
    raw: Mapping[str, str], errors: dict[str, str]
) -> _CommonFields | None:
    """共通欄を解析する。1つでも欠ければ None を返す（errors に理由が入る）。"""
    ticker = _parse_ticker(raw.get(TICKER_FIELD, ""), errors)
    name = _parse_name(raw.get(NAME_FIELD, ""), errors)
    kind = _parse_kind(raw.get(KIND_FIELD, ""), errors)
    classification = _parse_classification(raw.get(CLASSIFICATION_FIELD, ""), errors)
    strategy = _parse_strategy(raw.get(STRATEGY_FIELD, ""), classification, errors)
    reason = _parse_reason(raw.get(REASON_FIELD, ""), errors)
    thesis = _parse_note(raw.get(THESIS_FIELD, ""), THESIS_FIELD, errors)
    hold_conditions = _parse_note(raw.get(HOLD_FIELD, ""), HOLD_FIELD, errors)
    review_conditions = _parse_note(raw.get(REVIEW_FIELD, ""), REVIEW_FIELD, errors)
    exit_reasons = _parse_note(raw.get(EXIT_FIELD, ""), EXIT_FIELD, errors)
    if ticker is None or name is None or kind is None or classification is None:
        return None
    return _CommonFields(
        ticker=ticker,
        name=name,
        kind=kind,
        classification=classification,
        strategy=strategy,
        reason=reason,
        thesis=thesis,
        hold_conditions=hold_conditions,
        review_conditions=review_conditions,
        exit_reasons=exit_reasons,
    )


def _check_entry_required(
    strategy: SatelliteStrategy | None,
    entry_date: date | None,
    entry_price_micros: int | None,
    existing: StoredInstrument | None,
    errors: dict[str, str],
) -> None:
    """戦略ごとの必須（判断 4・5）。値が入っていて誤りだった欄には重ねて言わない。

    新規: 乗換戦略は買った日と買値、育成戦略は買った日、長期保有はどちらも任意。
    編集: 買った日は空のまま保存できる（移行した銘柄のため）。乗換戦略の買値は、今買値のある銘柄では
    空にできず、ほかの枠から付け替えるときは要る。今空の乗換戦略の銘柄は、空のまま保存できる。
    """
    if strategy is None:
        return
    if existing is None and entry_date is None and ENTRY_DATE_FIELD not in errors:
        errors[ENTRY_DATE_FIELD] = _DATE_REQUIRED
    if (
        strategy is not SatelliteStrategy.ROTATION
        or entry_price_micros is not None
        or ENTRY_PRICE_FIELD in errors
    ):
        return
    price_may_stay_empty = (
        existing is not None
        and existing.strategy is SatelliteStrategy.ROTATION
        and existing.entry_price_micros is None
    )
    if not price_may_stay_empty:
        errors[ENTRY_PRICE_FIELD] = _PRICE_REQUIRED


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
    """保有フォーム。買った日と 1 株の買値は戦略ごとに必須かどうかが違う（判断 4〜6）。

    `existing` は編集のときの今の保存値（新規は None）。移行した銘柄は買った日が空のこと
    があるので、編集では必須の当て方が変わる。`today` は試験で時計を固定するための引数。
    """
    errors: dict[str, str] = {}
    common = _parse_common(raw, errors)
    entry_date = _parse_entry_date(
        raw.get(ENTRY_DATE_FIELD, ""), today or today_jst(), errors
    )
    entry_price_micros = _parse_entry_price(
        raw.get(ENTRY_PRICE_FIELD, ""),
        existing.entry_price_micros if existing is not None else None,
        errors,
    )
    _check_entry_required(
        common.strategy if common is not None else None,
        entry_date,
        entry_price_micros,
        existing,
        errors,
    )
    if errors or common is None:
        return None, errors
    return (
        InstrumentInput(
            ticker=common.ticker,
            name=common.name,
            kind=common.kind,
            classification=common.classification,
            strategy=common.strategy,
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
            classification=common.classification,
            strategy=common.strategy,
            reason=common.reason,
            thesis=common.thesis,
            hold_conditions=common.hold_conditions,
            review_conditions=common.review_conditions,
            exit_reasons=common.exit_reasons,
        ),
        errors,
    )


@dataclass(frozen=True)
class StrategyOption:
    """戦略 <select> の選択肢1件。ラベルは STRATEGY_LABEL から作る（直書き禁止）。"""

    value: str
    label: str


# 空欄（未選択）+ 戦略2種。順序は STRATEGY_LABEL の定義順。
STRATEGY_OPTIONS: tuple[StrategyOption, ...] = (
    StrategyOption(value="", label="選択してください"),
    *(
        StrategyOption(value=strategy.value, label=label)
        for strategy, label in STRATEGY_LABEL.items()
    ),
)


# 買った日・買値の補足（登録は必須の決まり、編集は移行した銘柄が空のまま保存できる決まり）
ENTRY_DATE_NOTE_NEW = "乗換戦略と育成戦略では必須。長期保有は空でも保存できます"
ENTRY_DATE_NOTE_EDIT = "空のままでも保存できます（乗換戦略と育成戦略は、分かれば入れてください）"
ENTRY_PRICE_NOTE_NEW = "乗換戦略では必須。小数は4桁まで。SBI 証券の約定の値を入れます"
ENTRY_PRICE_NOTE_EDIT = (
    "乗換戦略で買値が入っている銘柄は空にできません（空だった銘柄は空のまま保存できます）。"
    "小数は4桁まで。SBI 証券の約定の値を入れます"
)


@dataclass(frozen=True)
class InstrumentFormView:
    """登録・編集フォーム1枚分。値は文字列のまま持つ（再表示で入力を保持）。"""

    nav: tuple[NavItem, ...]
    title: str
    action: str
    show_entry: bool
    classification_label: str
    ticker_value: str = ""
    name_value: str = ""
    kind_value: str = ""
    classification_value: str = ""
    strategy_value: str = ""
    strategy_options: tuple[StrategyOption, ...] = STRATEGY_OPTIONS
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
    # 買った日・買値の補足。登録と編集で必須の当て方が違うので文も分ける
    entry_date_note: str = ENTRY_DATE_NOTE_NEW
    entry_price_note: str = ENTRY_PRICE_NOTE_NEW


def build_instrument_form(
    *,
    title: str,
    action: str,
    show_entry: bool,
    classification_label: str,
    values: Mapping[str, str],
    errors: Mapping[str, str] | None = None,
    delete_path: str | None = None,
    current_path: str = "/settings",
    show_reason: bool = False,
    entry_price_source: EntryPriceSource | None = None,
) -> InstrumentFormView:
    """GET（values=現在値 or 空）と POST 再表示（values=生入力）の両方を担う。

    `entry_price_source` は編集のときの今の出どころ（新規は None）。約定でなければ表示名を添える。
    """
    return InstrumentFormView(
        nav=build_nav(current_path),
        title=title,
        action=action,
        show_entry=show_entry,
        classification_label=classification_label,
        ticker_value=values.get(TICKER_FIELD, ""),
        name_value=values.get(NAME_FIELD, ""),
        kind_value=values.get(KIND_FIELD, ""),
        classification_value=values.get(CLASSIFICATION_FIELD, ""),
        strategy_value=values.get(STRATEGY_FIELD, ""),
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
        show_reason=show_reason,
        errors=dict(errors) if errors else {},
        delete_path=delete_path,
        # 理由欄を出すのは編集のときだけ（上の show_reason のコメント）
        entry_date_note=ENTRY_DATE_NOTE_EDIT if show_reason else ENTRY_DATE_NOTE_NEW,
        entry_price_note=ENTRY_PRICE_NOTE_EDIT if show_reason else ENTRY_PRICE_NOTE_NEW,
    )


def _format_entry_price(micros: int) -> str:
    """買値のプリフィル。普通は小数 2 桁（100.50）、細かい値は丸めずにそのまま（123.4567）。

    ⚠ 丸めると、保存のたびに買値が黙って変わる。
    """
    value = Decimal(micros) / _MICROS_DECIMAL
    two_places = value.quantize(Decimal("0.01"))
    if two_places == value:
        return f"{two_places:.2f}"
    return format(value.normalize(), "f")


def values_from_stored(stored: StoredInstrument) -> dict[str, str]:
    """編集 GET のプリフィル。$ や , は付けない（フォームは素の数値）。"""
    return {
        TICKER_FIELD: stored.ticker,
        NAME_FIELD: stored.name,
        KIND_FIELD: stored.kind.value,
        CLASSIFICATION_FIELD: stored.classification.value,
        STRATEGY_FIELD: stored.strategy.value if stored.strategy is not None else "",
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
