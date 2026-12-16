"""変更の記録を画面用の行に整える。ホームと資料室が共有する。

状態記号（▲ － ! ▼ ?）を付けない。5記号は状態を表す約束で、記録は状態では
なく出来事だから。付けると記号が「変化の向き」と「出来事の存在」の二つを
指すことになり、意味が薄まる（設計書 2-1）。

「その結果いま上限を超えているか」は銘柄側の ! が既に表しているので、
役割は重ならない。
"""

from dataclasses import dataclass
from decimal import Decimal

from src.domain.labels import CLASSIFICATION_LABEL, STRATEGY_LABEL
from src.domain.rule_changes import RuleField
from src.domain.types import Classification, SatelliteStrategy
from src.storage.rule_changes_repo import StoredRuleChange
from src.view import format as fmt

_CENTS = Decimal("100")

_FIELD_LABEL = {
    RuleField.CLASSIFICATION: "区分",
    RuleField.STRATEGY: "戦略",
    RuleField.ROTATION_LIMIT: "乗換上限",
    RuleField.MULTIBAGGER_LIMIT: "育成上限",
    RuleField.MAX_HOLDINGS: "銘柄数上限",
    RuleField.PROTECTION_READY_PCT: "利益保護（準備）",
    RuleField.PROTECTION_ACTIVE_PCT: "利益保護（強化）",
    RuleField.PROTECTION_TRAILING_PCT: "利益保護（トレーリング）",
    RuleField.EARNINGS_RISK_DAYS: "決算接近の営業日数",
}

# 利益保護の閾値・決算接近の営業日数は常に値を持つ（None を取らない）
_PERCENT_FIELDS = frozenset(
    {
        RuleField.PROTECTION_READY_PCT,
        RuleField.PROTECTION_ACTIVE_PCT,
        RuleField.PROTECTION_TRAILING_PCT,
    }
)


@dataclass(frozen=True)
class RuleChangeRowView:
    """記録1行。状態記号もバッジも持たない。"""

    date_text: str
    # 銘柄コード。上限額の変更は銘柄に紐づかないので空文字
    target_text: str
    field_label: str
    old_text: str
    new_text: str
    reason_text: str | None


def _value_text(field: RuleField, value: str | None) -> str:
    """変更記録の値を表示用の文字列にする。

    ⚠ None が正常なのは STRATEGY（コアは戦略を持たない）と
    MAX_HOLDINGS（「上限を設けない」という決定）だけ。
    それ以外で None なら記録が壊れているので、握り潰さず例外にする
    （2026-09-08 裁定。従来は Decimal(None) の TypeError で落ちており、
    原因が読み取れなかった）。
    """
    if field is RuleField.CLASSIFICATION:
        if value is None:
            raise ValueError(f"区分の変更記録に値がありません: {field}")
        return CLASSIFICATION_LABEL[Classification(value)]
    if field is RuleField.STRATEGY:
        if value is None:
            return "なし"
        return STRATEGY_LABEL[SatelliteStrategy(value)]
    if field is RuleField.MAX_HOLDINGS:
        # None は「上限を設けない」という決定であって未設定ではない
        return "上限なし" if value is None else value
    if field in _PERCENT_FIELDS:
        if value is None:
            raise ValueError(f"利益保護の閾値の変更記録に値がありません: {field}")
        return f"{value}%"
    if field is RuleField.EARNINGS_RISK_DAYS:
        if value is None:
            raise ValueError(f"決算接近の営業日数の変更記録に値がありません: {field}")
        return f"{value}営業日"
    # 上限額はセント整数の文字列で入っている（設計書 4-4）
    if value is None:
        raise ValueError(f"上限額の変更記録に値がありません: {field}")
    return fmt.money(Decimal(value) / _CENTS)


def build_rule_change_rows(
    stored: tuple[StoredRuleChange, ...],
) -> tuple[RuleChangeRowView, ...]:
    return tuple(
        RuleChangeRowView(
            # DB の日時は naive UTC。JST の暦日へ直すのは fmt.ymd_from_utc の役割
            date_text=fmt.ymd_from_utc(item.occurred_at),
            target_text=item.symbol or "",
            field_label=_FIELD_LABEL[item.field],
            old_text=_value_text(item.field, item.old_value),
            new_text=_value_text(item.field, item.new_value),
            reason_text=item.reason,
        )
        for item in stored
    )
