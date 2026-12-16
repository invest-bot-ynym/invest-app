"""銘柄登録フォームの解析と検証。文字列 → 値への変換はここだけ。

検証ルールは instruments 仕様 4章の確定値。エラー文言も View 層のここが持つ
（テンプレート直書きだと分岐ごと検証できない——BROKEN 混入事故の教訓）。
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from src.domain.labels import STRATEGY_LABEL
from src.domain.types import Classification, SatelliteStrategy, SecurityKind
from src.storage.instruments_repo import StoredInstrument
from src.view.nav import build_nav
from src.view.sections import NavItem

TICKER_FIELD = "ticker"
NAME_FIELD = "name"
KIND_FIELD = "kind"
CLASSIFICATION_FIELD = "classification"
STRATEGY_FIELD = "strategy"
QUANTITY_FIELD = "quantity"
COST_FIELD = "average_cost"
REASON_FIELD = "reason"
THESIS_FIELD = "thesis"
HOLD_FIELD = "hold_conditions"
REVIEW_FIELD = "review_conditions"
EXIT_FIELD = "exit_reasons"

_TICKER_RE = re.compile(r"^[A-Z0-9.]{1,10}$")
_NAME_MAX = 100
_AMOUNT_MAX = Decimal("1000000")
_REASON_MAX = 200
_NOTE_MAX = 2000

_PAIR_ERROR = "数量と取得単価は両方入力するか、両方空にしてください"


@dataclass(frozen=True)
class InstrumentInput:
    """検証を通ったフォーム入力。status は呼び出し側（ルート）が決める。"""

    ticker: str
    name: str
    kind: SecurityKind
    classification: Classification
    strategy: SatelliteStrategy | None = None
    quantity: Decimal | None = None
    average_cost: Decimal | None = None
    # 区分・戦略を変えた理由。任意入力なので空を許す（設計書 2章）
    reason: str | None = None
    # 投資理由・継続条件・見直し条件・売却理由（自由文・任意。4a）
    thesis: str | None = None
    hold_conditions: str | None = None
    review_conditions: str | None = None
    exit_reasons: str | None = None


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


def _parse_amount(
    raw_value: str,
    field: str,
    errors: dict[str, str],
    *,
    max_scale: int,
    zero_error: str,
    max_error: str,
    scale_error: str,
) -> Decimal | None:
    """空欄は None（正常）。数量と単価では桁ルールと文言だけが違う。"""
    text = raw_value.strip().replace(",", "")
    if not text:
        return None
    try:
        value = Decimal(text)
    except InvalidOperation:
        errors[field] = "数値で入力してください"
        return None
    if not value.is_finite():
        errors[field] = "数値で入力してください"
        return None
    if value <= 0:
        errors[field] = zero_error
        return None
    if value >= _AMOUNT_MAX:
        errors[field] = max_error
        return None
    # is_finite() 済みなので exponent は必ず int（型チェッカーは追えないので明示する）
    if -int(value.as_tuple().exponent) > max_scale:
        errors[field] = scale_error
        return None
    return value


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


def parse_holding_form(
    raw: Mapping[str, str],
) -> tuple[InstrumentInput | None, dict[str, str]]:
    """保有フォーム。数量・単価は「両方入れるか両方空」（仕様 4章）。"""
    errors: dict[str, str] = {}
    common = _parse_common(raw, errors)
    quantity = _parse_amount(
        raw.get(QUANTITY_FIELD, ""),
        QUANTITY_FIELD,
        errors,
        max_scale=4,
        zero_error="0 より大きい数量を入力してください",
        max_error="1,000,000 未満で入力してください",
        scale_error="小数は4桁までです",
    )
    average_cost = _parse_amount(
        raw.get(COST_FIELD, ""),
        COST_FIELD,
        errors,
        max_scale=2,
        zero_error="0 より大きい金額を入力してください",
        max_error="1,000,000.00 未満で入力してください",
        scale_error="小数は2桁までです",
    )
    if (
        (quantity is None) != (average_cost is None)
        and QUANTITY_FIELD not in errors
        and COST_FIELD not in errors
    ):
        errors[QUANTITY_FIELD] = _PAIR_ERROR
    if errors or common is None:
        return None, errors
    return (
        InstrumentInput(
            ticker=common.ticker,
            name=common.name,
            kind=common.kind,
            classification=common.classification,
            strategy=common.strategy,
            quantity=quantity,
            average_cost=average_cost,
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
    """候補フォーム。数量・単価の欄は無い（仕様 3-2）。"""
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


@dataclass(frozen=True)
class InstrumentFormView:
    """登録・編集フォーム1枚分。値は文字列のまま持つ（再表示で入力を保持）。"""

    nav: tuple[NavItem, ...]
    title: str
    action: str
    show_amounts: bool
    classification_label: str
    ticker_value: str = ""
    name_value: str = ""
    kind_value: str = ""
    classification_value: str = ""
    strategy_value: str = ""
    strategy_options: tuple[StrategyOption, ...] = STRATEGY_OPTIONS
    quantity_value: str = ""
    cost_value: str = ""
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


def build_instrument_form(
    *,
    title: str,
    action: str,
    show_amounts: bool,
    classification_label: str,
    values: Mapping[str, str],
    errors: Mapping[str, str] | None = None,
    delete_path: str | None = None,
    current_path: str = "/settings",
    show_reason: bool = False,
) -> InstrumentFormView:
    """GET（values=現在値 or 空）と POST 再表示（values=生入力）の両方を担う。"""
    return InstrumentFormView(
        nav=build_nav(current_path),
        title=title,
        action=action,
        show_amounts=show_amounts,
        classification_label=classification_label,
        ticker_value=values.get(TICKER_FIELD, ""),
        name_value=values.get(NAME_FIELD, ""),
        kind_value=values.get(KIND_FIELD, ""),
        classification_value=values.get(CLASSIFICATION_FIELD, ""),
        strategy_value=values.get(STRATEGY_FIELD, ""),
        quantity_value=values.get(QUANTITY_FIELD, ""),
        cost_value=values.get(COST_FIELD, ""),
        reason_value=values.get(REASON_FIELD, ""),
        thesis_value=values.get(THESIS_FIELD, ""),
        hold_value=values.get(HOLD_FIELD, ""),
        review_value=values.get(REVIEW_FIELD, ""),
        exit_value=values.get(EXIT_FIELD, ""),
        show_reason=show_reason,
        errors=dict(errors) if errors else {},
        delete_path=delete_path,
    )


def values_from_stored(stored: StoredInstrument) -> dict[str, str]:
    """編集 GET のプリフィル。$ や , は付けない（フォームは素の数値）。"""
    return {
        TICKER_FIELD: stored.ticker,
        NAME_FIELD: stored.name,
        KIND_FIELD: stored.kind.value,
        CLASSIFICATION_FIELD: stored.classification.value,
        STRATEGY_FIELD: stored.strategy.value if stored.strategy is not None else "",
        QUANTITY_FIELD: str(stored.quantity) if stored.quantity is not None else "",
        COST_FIELD: (
            f"{stored.average_cost:.2f}" if stored.average_cost is not None else ""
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
