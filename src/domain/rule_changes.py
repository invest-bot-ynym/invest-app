"""運用ルールの変更を差分として取り出す。DB もネットワークも触らない純粋関数。

記録するのは「原本がどこにも無い変更」だけ。取得金額は実際の売買の反映で
原本が証券会社側にあるため、ここでは扱わない（設計書 1章）。

リポジトリに「何を記録すべきか」を持たせないための切り出しでもある。
リポジトリはこの関数が返した行を保存するだけになる（設計書 5章）。
"""

from dataclasses import dataclass
from enum import StrEnum

from src.domain.types import Classification, SatelliteStrategy, Settings


class RuleField(StrEnum):
    """記録する項目。内部名は英語（表示は view が日本語にする）。

    ROTATION_LIMIT・MULTIBAGGER_LIMIT・MAX_HOLDINGS は新しく書かない。
    過去の行を読めるように名前だけ残す（設計 4-1）。
    """

    CLASSIFICATION = "classification"
    STRATEGY = "strategy"
    ROTATION_LIMIT = "rotation_limit"
    MULTIBAGGER_LIMIT = "multibagger_limit"
    MAX_HOLDINGS = "max_holdings"
    PROTECTION_READY_PCT = "protection_ready_pct"
    PROTECTION_ACTIVE_PCT = "protection_active_pct"
    PROTECTION_TRAILING_PCT = "protection_trailing_pct"
    EARNINGS_RISK_DAYS = "earnings_risk_days"


@dataclass(frozen=True)
class InstrumentRuleState:
    """1銘柄のうち、上限に関わる属性だけを取り出したもの。"""

    classification: Classification
    strategy: SatelliteStrategy | None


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
    """区分・戦略の差分を返す。変わっていない項目は返さない。

    理由は返る全件に同じものを付ける（1回の編集は1つの判断だから）。
    差分が無ければ空を返すので、理由だけが残ることはない。
    """
    changes: list[RuleChange] = []
    if before.classification is not after.classification:
        changes.append(
            RuleChange(
                field=RuleField.CLASSIFICATION,
                old_value=before.classification.value,
                new_value=after.classification.value,
                instrument_id=instrument_id,
                symbol=symbol,
                reason=reason,
            )
        )
    if before.strategy is not after.strategy:
        changes.append(
            RuleChange(
                field=RuleField.STRATEGY,
                old_value=None if before.strategy is None else before.strategy.value,
                new_value=None if after.strategy is None else after.strategy.value,
                instrument_id=instrument_id,
                symbol=symbol,
                reason=reason,
            )
        )
    return tuple(changes)


def settings_rule_changes(before: Settings, after: Settings) -> tuple[RuleChange, ...]:
    """利益保護の閾値と決算接近の営業日数の差分を返す。

    設定フォームに理由欄は無いので reason は付かない。銘柄にも紐づかない
    （全銘柄に一斉に効く変更なので、特定の銘柄の記録ではない）。
    上限の金額と保有の数の上限は外したので、その行は新しく書かない
    （過去に書いた行は `RuleField` の名前を残して読めるようにしてある）。
    """
    changes: list[RuleChange] = []
    if before.protection_ready_pct != after.protection_ready_pct:
        changes.append(
            RuleChange(
                field=RuleField.PROTECTION_READY_PCT,
                old_value=str(before.protection_ready_pct),
                new_value=str(after.protection_ready_pct),
            )
        )
    if before.protection_active_pct != after.protection_active_pct:
        changes.append(
            RuleChange(
                field=RuleField.PROTECTION_ACTIVE_PCT,
                old_value=str(before.protection_active_pct),
                new_value=str(after.protection_active_pct),
            )
        )
    if before.protection_trailing_pct != after.protection_trailing_pct:
        changes.append(
            RuleChange(
                field=RuleField.PROTECTION_TRAILING_PCT,
                old_value=str(before.protection_trailing_pct),
                new_value=str(after.protection_trailing_pct),
            )
        )
    if before.earnings_risk_days != after.earnings_risk_days:
        changes.append(
            RuleChange(
                field=RuleField.EARNINGS_RISK_DAYS,
                old_value=str(before.earnings_risk_days),
                new_value=str(after.earnings_risk_days),
            )
        )
    return tuple(changes)
