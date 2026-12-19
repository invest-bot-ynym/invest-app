"""設定編集フォームの解析と検証。文字列 → Settings への変換はここだけ。

エラー文言も View 層のここが持つ（テンプレート直書きだと分岐ごと検証
できない——BROKEN 混入事故の教訓）。検証ルールは設定編集仕様 3章。
"""

from collections.abc import Mapping
from dataclasses import dataclass

from src.domain.types import Settings
from src.view.nav import build_nav
from src.view.sections import NavItem

PROTECTION_READY_FIELD = "protection_ready_pct"
PROTECTION_ACTIVE_FIELD = "protection_active_pct"
PROTECTION_TRAILING_FIELD = "protection_trailing_pct"
EARNINGS_RISK_DAYS_FIELD = "earnings_risk_days"

_PERCENT_MIN = 1
_PERCENT_MAX = 999
_EARNINGS_RISK_DAYS_MIN = 1
_EARNINGS_RISK_DAYS_MAX = 999


def _parse_required_int(
    raw_value: str,
    field: str,
    errors: dict[str, str],
    *,
    minimum: int,
    maximum: int,
    range_error: str,
) -> int | None:
    """空欄を許さない整数項目。利益保護の閾値・決算接近の営業日数用（9-4・9-6）。"""
    text = raw_value.strip()
    if not text:
        errors[field] = "入力してください"
        return None
    try:
        value = int(text)
    except ValueError:
        errors[field] = "整数で入力してください"
        return None
    if not minimum <= value <= maximum:
        errors[field] = range_error
        return None
    return value


def parse_rules_form(
    raw: Mapping[str, str],
) -> tuple[Settings | None, dict[str, str]]:
    """フォーム入力を検証する。NG なら (None, 項目名→文言)。OK なら (Settings, {})。"""
    errors: dict[str, str] = {}
    ready = _parse_required_int(
        raw.get(PROTECTION_READY_FIELD, ""),
        PROTECTION_READY_FIELD,
        errors,
        minimum=_PERCENT_MIN,
        maximum=_PERCENT_MAX,
        range_error="1〜999 の範囲で入力してください",
    )
    active = _parse_required_int(
        raw.get(PROTECTION_ACTIVE_FIELD, ""),
        PROTECTION_ACTIVE_FIELD,
        errors,
        minimum=_PERCENT_MIN,
        maximum=_PERCENT_MAX,
        range_error="1〜999 の範囲で入力してください",
    )
    trailing = _parse_required_int(
        raw.get(PROTECTION_TRAILING_FIELD, ""),
        PROTECTION_TRAILING_FIELD,
        errors,
        minimum=_PERCENT_MIN,
        maximum=_PERCENT_MAX,
        range_error="1〜999 の範囲で入力してください",
    )
    earnings_risk_days = _parse_required_int(
        raw.get(EARNINGS_RISK_DAYS_FIELD, ""),
        EARNINGS_RISK_DAYS_FIELD,
        errors,
        minimum=_EARNINGS_RISK_DAYS_MIN,
        maximum=_EARNINGS_RISK_DAYS_MAX,
        range_error="1〜999 の範囲で入力してください",
    )
    # 3値の大小関係（準備 < 強化 < トレーリング）は範囲チェックを個別に通った
    # ものだけ見る。個別エラーが既にあるのに順序エラーまで重ねると読みにくい
    if (
        ready is not None
        and active is not None
        and ready >= active
        and PROTECTION_ACTIVE_FIELD not in errors
    ):
        errors[PROTECTION_ACTIVE_FIELD] = "準備の値より大きくしてください"
    if (
        active is not None
        and trailing is not None
        and active >= trailing
        and PROTECTION_ACTIVE_FIELD not in errors
        and PROTECTION_TRAILING_FIELD not in errors
    ):
        errors[PROTECTION_TRAILING_FIELD] = "強化の値より大きくしてください"
    # 値の None も明示的に見る。「errors が空なら値が揃っている」は型で表せない
    if (
        errors
        or ready is None
        or active is None
        or trailing is None
        or earnings_risk_days is None
    ):
        return None, errors
    return (
        Settings(
            protection_ready_pct=ready,
            protection_active_pct=active,
            protection_trailing_pct=trailing,
            earnings_risk_days=earnings_risk_days,
        ),
        errors,
    )


@dataclass(frozen=True)
class RulesEditView:
    """編集フォーム1枚分。値は文字列のまま持つ（再表示で入力を保持するため）。"""

    nav: tuple[NavItem, ...]
    protection_ready_value: str
    protection_active_value: str
    protection_trailing_value: str
    earnings_risk_days_value: str
    protection_ready_error: str | None = None
    protection_active_error: str | None = None
    protection_trailing_error: str | None = None
    earnings_risk_days_error: str | None = None


def build_rules_edit(
    stored: Settings, current_path: str = "/settings"
) -> RulesEditView:
    """GET 用。現在値をフォームの初期値に写す。"""
    return RulesEditView(
        nav=build_nav(current_path),
        protection_ready_value=str(stored.protection_ready_pct),
        protection_active_value=str(stored.protection_active_pct),
        protection_trailing_value=str(stored.protection_trailing_pct),
        earnings_risk_days_value=str(stored.earnings_risk_days),
    )


def build_rules_edit_from_raw(
    raw: Mapping[str, str],
    errors: Mapping[str, str],
    current_path: str = "/settings",
) -> RulesEditView:
    """検証 NG の再表示用。入力値をそのまま保持する。"""
    return RulesEditView(
        nav=build_nav(current_path),
        protection_ready_value=raw.get(PROTECTION_READY_FIELD, ""),
        protection_active_value=raw.get(PROTECTION_ACTIVE_FIELD, ""),
        protection_trailing_value=raw.get(PROTECTION_TRAILING_FIELD, ""),
        earnings_risk_days_value=raw.get(EARNINGS_RISK_DAYS_FIELD, ""),
        protection_ready_error=errors.get(PROTECTION_READY_FIELD),
        protection_active_error=errors.get(PROTECTION_ACTIVE_FIELD),
        protection_trailing_error=errors.get(PROTECTION_TRAILING_FIELD),
        earnings_risk_days_error=errors.get(EARNINGS_RISK_DAYS_FIELD),
    )
