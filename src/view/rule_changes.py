"""変更の記録を画面用の行に整える。ホームと設定が共有する。

状態記号（▲ － ! ▼ ?）を付けない。5記号は状態を表す約束で、記録は状態では
なく出来事だから。付けると記号が「変化の向き」と「出来事の存在」の二つを
指すことになり、意味が薄まる（設計書 2-1）。

「その結果いま上限を超えているか」は銘柄側の ! が既に表しているので、
役割は重ならない。
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from src.analysis.segments import Segment
from src.domain.labels import SEGMENT_LABEL
from src.domain.rule_changes import RuleField
from src.storage.rule_changes_repo import StoredRuleChange
from src.view import format as fmt

_CENTS = Decimal("100")
_MILLI = Decimal("1000")

_FIELD_LABEL = {
    RuleField.CLASSIFICATION: "区分",
    RuleField.STRATEGY: "戦略",
    RuleField.ROTATION_LIMIT: "rotation 上限",
    RuleField.MULTIBAGGER_LIMIT: "multibagger 上限",
    RuleField.MAX_HOLDINGS: "銘柄数上限",
    RuleField.PROTECTION_READY_PCT: "利益保護（準備）",
    RuleField.PROTECTION_ACTIVE_PCT: "利益保護（強化）",
    RuleField.PROTECTION_TRAILING_PCT: "利益保護（トレーリング）",
    RuleField.EARNINGS_RISK_DAYS: "決算接近の営業日数",
    RuleField.SEGMENT: "枠",
    RuleField.ROTATION_STOP_PCT: "損切り線",
    RuleField.ROTATION_TRAIL_PCT: "利益保護線",
    RuleField.ROTATION_TIMEOUT_DAYS: "時間切れ",
    RuleField.MULTIBAGGER_DRAWDOWN_PCT: "急落線",
    RuleField.MULTIBAGGER_SHARE_INCREASE_PCT: "株式数増加",
    RuleField.MULTIBAGGER_VTI_LAG_YEARS: "VTI との比較",
    RuleField.THESIS_SIGNALS_ENABLED: "仮説の合図",
    RuleField.ROTATION_SURGE_PCT: "ゲージがあふれる伸び（rotation）",
    RuleField.MULTIBAGGER_SURGE_PCT: "ゲージがあふれる伸び（multibagger）",
    RuleField.SWITCH_SIGNAL_ENABLED: "乗り換えの合図",
    RuleField.SWITCH_MARGIN_PT: "乗り換えの差",
    RuleField.CANDIDATE_COUNT: "候補を出す数",
    RuleField.TRADE_COST_MILLI_PCT: "手数料の率",
    RuleField.GAIN_TAX_MILLI_PCT: "譲渡益の税の率",
    RuleField.DIVIDEND_TAX_US_MILLI_PCT: "配当の税の率（米国）",
    RuleField.DIVIDEND_TAX_JP_MILLI_PCT: "配当の税の率（国内）",
}

# 値の後ろに付ける単位。どれも常に値を持つ（None を取らない）
_UNIT = {
    RuleField.PROTECTION_READY_PCT: "%",
    RuleField.PROTECTION_ACTIVE_PCT: "%",
    RuleField.PROTECTION_TRAILING_PCT: "%",
    RuleField.EARNINGS_RISK_DAYS: "営業日",
    RuleField.ROTATION_STOP_PCT: "%",
    RuleField.ROTATION_TRAIL_PCT: "%",
    RuleField.ROTATION_TIMEOUT_DAYS: "取引日",
    RuleField.MULTIBAGGER_DRAWDOWN_PCT: "%",
    RuleField.MULTIBAGGER_SHARE_INCREASE_PCT: "%",
    RuleField.MULTIBAGGER_VTI_LAG_YEARS: "年",
    RuleField.ROTATION_SURGE_PCT: "%",
    RuleField.MULTIBAGGER_SURGE_PCT: "%",
    RuleField.SWITCH_MARGIN_PT: "ポイント",
    RuleField.CANDIDATE_COUNT: "",
}

# 率は千分の 1 % の整数で入っている
_MILLI_PCT_FIELDS = frozenset(
    {
        RuleField.TRADE_COST_MILLI_PCT,
        RuleField.GAIN_TAX_MILLI_PCT,
        RuleField.DIVIDEND_TAX_US_MILLI_PCT,
        RuleField.DIVIDEND_TAX_JP_MILLI_PCT,
    }
)

# 過去の行（区分・戦略）の表示名。今の画面からは無くなったので、ここだけが持つ
_OLD_CLASSIFICATION_LABEL = {"core": "core", "satellite": "戦略運用"}
_OLD_STRATEGY_LABEL = {"rotation": "rotation", "multibagger": "multibagger"}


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
    if field is RuleField.STRATEGY:
        return "なし" if value is None else _OLD_STRATEGY_LABEL[value]
    if field is RuleField.MAX_HOLDINGS:
        # None は「上限を設けない」という決定であって未設定ではない
        return "上限なし" if value is None else value
    if value is None:
        raise ValueError(f"変更記録に値がありません: {field}")
    if field is RuleField.CLASSIFICATION:
        return _OLD_CLASSIFICATION_LABEL[value]
    if field is RuleField.SEGMENT:
        return SEGMENT_LABEL[Segment(value)]
    if field is RuleField.SWITCH_SIGNAL_ENABLED:
        return {"true": "出す", "false": "出さない"}[value]
    if field is RuleField.THESIS_SIGNALS_ENABLED:
        return {"true": "出す", "false": "止める"}[value]
    if field in _MILLI_PCT_FIELDS:
        return f"{Decimal(value) / _MILLI:f}%"
    if field in _UNIT:
        return f"{value}{_UNIT[field]}"
    # 上限額はセント整数の文字列で入っている（設計書 4-4）
    return fmt.money(Decimal(value) / _CENTS)


def build_rule_change_rows(
    stored: tuple[StoredRuleChange, ...], *, today: date
) -> tuple[RuleChangeRowView, ...]:
    return tuple(
        RuleChangeRowView(
            # DB の日時は naive UTC。日本時間の暦日へ直して出す
            date_text=fmt.short_day(fmt.to_jst(item.occurred_at).date(), today=today),
            target_text=item.symbol or "",
            field_label=_FIELD_LABEL[item.field],
            old_text=_value_text(item.field, item.old_value),
            new_text=_value_text(item.field, item.new_value),
            reason_text=item.reason,
        )
        for item in stored
    )
