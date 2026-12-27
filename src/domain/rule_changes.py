"""運用ルールの変更を差分として取り出す。DB もネットワークも触らない純粋関数。

記録するのは「原本がどこにも無い変更」だけ。取得金額は実際の売買の反映で
原本が証券会社側にあるため、ここでは扱わない（設計書 1章）。

リポジトリに「何を記録すべきか」を持たせないための切り出しでもある。
リポジトリはこの関数が返した行を保存するだけになる（設計書 5章）。
"""

from dataclasses import dataclass, fields
from enum import StrEnum

from src.analysis.segments import Segment
from src.domain.types import Settings


class RuleField(StrEnum):
    """記録する項目。内部名は英語（表示は view が日本語にする）。

    CLASSIFICATION・STRATEGY・ROTATION_LIMIT・MULTIBAGGER_LIMIT・MAX_HOLDINGS・PROTECTION_* は
    新しく書かない。過去の行を読めるように名前だけ残す。
    `Settings` の項目の値は、項目の名前と同じにする（差分を項目の名前から引くため）。
    """

    CLASSIFICATION = "classification"
    STRATEGY = "strategy"
    ROTATION_LIMIT = "rotation_limit"
    MULTIBAGGER_LIMIT = "multibagger_limit"
    MAX_HOLDINGS = "max_holdings"
    PROTECTION_READY_PCT = "protection_ready_pct"
    PROTECTION_ACTIVE_PCT = "protection_active_pct"
    PROTECTION_TRAILING_PCT = "protection_trailing_pct"
    SEGMENT = "segment"
    ROTATION_STOP_PCT = "rotation_stop_pct"
    ROTATION_TRAIL_PCT = "rotation_trail_pct"
    ROTATION_TIMEOUT_DAYS = "rotation_timeout_days"
    MULTIBAGGER_DRAWDOWN_PCT = "multibagger_drawdown_pct"
    MULTIBAGGER_SHARE_INCREASE_PCT = "multibagger_share_increase_pct"
    MULTIBAGGER_VTI_LAG_YEARS = "multibagger_vti_lag_years"
    THESIS_SIGNALS_ENABLED = "thesis_signals_enabled"
    EARNINGS_RISK_DAYS = "earnings_risk_days"
    ROTATION_SURGE_PCT = "rotation_surge_pct"
    MULTIBAGGER_SURGE_PCT = "multibagger_surge_pct"
    SWITCH_SIGNAL_ENABLED = "switch_signal_enabled"
    SWITCH_MARGIN_PT = "switch_margin_pt"
    CANDIDATE_COUNT = "candidate_count"
    TRADE_COST_MILLI_PCT = "trade_cost_milli_pct"
    GAIN_TAX_MILLI_PCT = "gain_tax_milli_pct"
    DIVIDEND_TAX_US_MILLI_PCT = "dividend_tax_us_milli_pct"
    DIVIDEND_TAX_JP_MILLI_PCT = "dividend_tax_jp_milli_pct"


@dataclass(frozen=True)
class InstrumentRuleState:
    """1銘柄のうち、記録の対象になる属性だけを取り出したもの。"""

    segment: Segment


@dataclass(frozen=True)
class RuleChange:
    """記録1件。値は内部表現の文字列で持つ（設計書 4-4）。"""

    field: RuleField
    old_value: str | None
    new_value: str | None
    instrument_id: int | None = None
    symbol: str | None = None
    reason: str | None = None


def instrument_rule_changes(
    before: InstrumentRuleState,
    after: InstrumentRuleState,
    *,
    instrument_id: int,
    symbol: str,
    reason: str | None = None,
) -> tuple[RuleChange, ...]:
    """枠の差分を返す。変わっていなければ空（理由だけが残ることはない）。"""
    if before.segment is after.segment:
        return ()
    return (
        RuleChange(
            field=RuleField.SEGMENT,
            old_value=before.segment.value,
            new_value=after.segment.value,
            instrument_id=instrument_id,
            symbol=symbol,
            reason=reason,
        ),
    )


def _value_string(value: int | bool) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def settings_rule_changes(before: Settings, after: Settings) -> tuple[RuleChange, ...]:
    """`Settings` の全部の項目の差分を返す。

    設定フォームに理由欄は無いので reason は付かない。銘柄にも紐づかない
    （全銘柄に一斉に効く変更なので、特定の銘柄の記録ではない）。
    """
    return tuple(
        RuleChange(
            field=RuleField(item.name),
            old_value=_value_string(getattr(before, item.name)),
            new_value=_value_string(getattr(after, item.name)),
        )
        for item in fields(Settings)
        if getattr(before, item.name) != getattr(after, item.name)
    )
