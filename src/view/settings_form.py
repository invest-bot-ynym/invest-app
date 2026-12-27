"""設定の 12 項目の表示と、編集フォームの解析・検証。文字列 → Settings への変換はここだけ。

エラー文言も View 層のここが持つ（テンプレート直書きだと分岐ごと検証
できない——BROKEN 混入事故の教訓）。範囲は `SETTING_RANGES` を読む（項目が画面の範囲を持てばそちら）。
`Settings` のほかの項目は画面に出さず、保存と「既定値に戻す」で今の値のまま残す。
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from decimal import Decimal

from src.analysis.segments import Segment
from src.analysis.signals import SignalKind
from src.domain.labels import SEGMENT_LABEL
from src.domain.types import DEFAULT_SETTINGS, SETTING_RANGES, Settings
from src.view import format as fmt
from src.view.nav import FrameView, Tab


@dataclass(frozen=True)
class _Rule:
    """画面に出す 1 項目の文言。`basis` は何を数えた値か、`shown` は値の見せ方（{} に値が入る）。"""

    name: str
    label: str
    basis: str
    shown: str
    unit: str
    # 画面だけの入力の範囲。None は `SETTING_RANGES`（DB の読み込みの検査にも使う）
    bounds: tuple[int, int] | None = None
    # 千分の 1 % の整数で持ち、画面では % の小数で見せて受ける
    is_rate: bool = False
    # 真偽値で持ち、画面では選ぶ欄（値は on・off）にする
    is_switch: bool = False


# 選ぶ欄の（値, 見せ方）
_SWITCH_OPTIONS = (("on", "出す"), ("off", "止める"))
_SWITCH_VALUE = {"on": True, "off": False}
_SWITCH_ERROR = "出すか止めるかを選んでください"

# 率の入力の形（整数部 1〜2 桁、小数は 3 桁まで。0〜99.999）
_RATE_PATTERN = re.compile(r"([0-9]{1,2})(?:\.([0-9]{1,3}))?")
_RATE_ERROR = "0〜99.999 の範囲で、小数は 3 桁までの数字で入力してください"

_GROUPS: tuple[tuple[str, tuple[_Rule, ...]], ...] = (
    (
        SEGMENT_LABEL[Segment.ROTATION],
        (
            _Rule("rotation_stop_pct", "損切り線", "買値からの下げ幅", "−{}%", "%"),
            _Rule("rotation_trail_pct", "利益保護線", "買ってからの高値からの下げ幅", "−{}%", "%"),
            _Rule("rotation_timeout_days", "時間切れ", "持ち始めてからの日数", "{} 取引日", "取引日"),
        ),
    ),
    (
        SEGMENT_LABEL[Segment.MULTIBAGGER],
        (
            _Rule("multibagger_drawdown_pct", "急落線", "買ってからの高値からの下げ幅", "−{}%", "%"),
            _Rule("multibagger_share_increase_pct", "株式数増加","1 年でこれを超えて増えたら知らせる", "{}%", "%"),
            _Rule("multibagger_vti_lag_years", "VTI との比較", "続けて負けたら知らせる年数", "{} 年", "年"),
            _Rule("thesis_signals_enabled", "仮説の合図", "仮説の崩れと停滞を見直しの合図に出すか", "{}", "", is_switch=True),
        ),
    ),
    ("共通", (_Rule("earnings_risk_days", "決算が近い", "決算日までの日数", "{} 営業日前から", "営業日"),)),
    ("候補", (_Rule("candidate_count", "候補を出す数", "1 つの枠で上から並べる数", "{} 銘柄", "銘柄", bounds=(1, 30)),)),
    (
        "成績の計算",
        (
            _Rule("trade_cost_milli_pct", "手数料", "片道。売買の金額に対する率", "{}%", "%", is_rate=True),
            _Rule("gain_tax_milli_pct", "譲渡益の税", "利益に対する率", "{}%", "%", is_rate=True),
            _Rule("dividend_tax_us_milli_pct", "配当の税（米国）", "米国で引かれる率", "{}%", "%", is_rate=True),
            _Rule("dividend_tax_jp_milli_pct", "配当の税（国内）", "国内で引かれる率", "{}%", "%", is_rate=True),
        ),
    ),
)

# 値の根拠（試した結果）を読める、合図の説明の画面
_GUIDE_OF: Mapping[str, SignalKind] = {
    "rotation_stop_pct": SignalKind.STOP,
    "rotation_trail_pct": SignalKind.TRAIL,
    "rotation_timeout_days": SignalKind.TIMEOUT,
    "multibagger_drawdown_pct": SignalKind.DRAWDOWN,
    "multibagger_share_increase_pct": SignalKind.GROWTH_WORSE,
    "multibagger_vti_lag_years": SignalKind.VTI_LAG,
}

_RULES: tuple[_Rule, ...] = tuple(rule for _, rules in _GROUPS for rule in rules)
RULE_FIELDS: tuple[str, ...] = tuple(rule.name for rule in _RULES)


def _value_text(rule: _Rule, value: int) -> str:
    """入力欄の値。率は末尾の 0 を出さない。"""
    if rule.is_switch:
        return "on" if value else "off"
    return f"{Decimal(value) / 1000:f}" if rule.is_rate else str(value)


def _shown_text(rule: _Rule, value: int) -> str:
    """表示に出す値。"""
    text = _value_text(rule, value)
    return rule.shown.format(dict(_SWITCH_OPTIONS)[text] if rule.is_switch else text)


@dataclass(frozen=True)
class RuleItemView:
    """設定 1 項目。`value` はフォームの値の文字列（再表示で入力を保持する）、`shown` は表示用の今の値。

    `default_text` は、保存済みの値が既定値と違うときだけ持つ。
    """

    name: str
    label: str
    basis: str
    unit: str
    value: str
    shown: str
    default_text: str | None = None
    error: str | None = None
    inputmode: str = "numeric"
    guide_href: str | None = None  # 値の根拠（合図の説明の画面）。合図の設定値だけ
    options: tuple[tuple[str, str], ...] = ()  # 選ぶ欄の（値, 見せ方）。あれば入力欄の代わりに出す
    sign: str = ""  # 欄の数字の前に置く記号（下げ幅の「−」）


@dataclass(frozen=True)
class RuleGroupView:
    title: str
    items: tuple[RuleItemView, ...]


def _item(rule: _Rule, stored: Settings, *, value: str, error: str | None = None) -> RuleItemView:
    current = getattr(stored, rule.name)
    default = getattr(DEFAULT_SETTINGS, rule.name)
    guide = _GUIDE_OF.get(rule.name)
    return RuleItemView(
        name=rule.name,
        label=rule.label,
        basis=rule.basis,
        unit=rule.unit,
        value=value,
        shown=_shown_text(rule, current),
        default_text=None if current == default else f"既定 {_shown_text(rule, default)}",
        error=error,
        inputmode="decimal" if rule.is_rate else "numeric",
        guide_href=None if guide is None else f"/signals/{guide.value}",
        options=_SWITCH_OPTIONS if rule.is_switch else (),
        sign=fmt.MINUS if rule.shown.startswith(fmt.MINUS) else "",
    )


def build_rule_groups(stored: Settings) -> tuple[RuleGroupView, ...]:
    """設定の画面に出す、今の値。"""
    return tuple(
        RuleGroupView(
            title,
            tuple(_item(r, stored, value=_value_text(r, getattr(stored, r.name))) for r in rules),
        )
        for title, rules in _GROUPS
    )


def parse_rules_form(
    raw: Mapping[str, str], current: Settings
) -> tuple[Settings | None, dict[str, str]]:
    """フォーム入力を検証する。NG なら (None, 項目名→文言)。OK なら (Settings, {})。

    画面に出さない項目は `current` の値のまま。
    """
    errors: dict[str, str] = {}
    values: dict[str, int] = {}
    for rule in _RULES:
        name = rule.name
        text = raw.get(name, "").strip()
        if not text:
            errors[name] = "入力してください"
            continue
        if rule.is_switch:
            if text in _SWITCH_VALUE:
                values[name] = _SWITCH_VALUE[text]
            else:
                errors[name] = _SWITCH_ERROR
            continue
        if rule.is_rate:
            matched = _RATE_PATTERN.fullmatch(text)
            if matched is None:
                errors[name] = _RATE_ERROR
            else:
                whole, fraction = matched.groups()
                values[name] = int(whole) * 1000 + int((fraction or "").ljust(3, "0"))
            continue
        try:
            value = int(text)
        except ValueError:
            errors[name] = "整数で入力してください"
            continue
        low, high = rule.bounds or SETTING_RANGES[name]
        if not low <= value <= high:
            errors[name] = f"{low}〜{high} の範囲で入力してください"
            continue
        values[name] = value
    if errors:
        return None, errors
    return replace(current, **values), errors  # type: ignore[arg-type]


def reset_rules(current: Settings) -> Settings:
    """画面に出す項目だけを既定値に戻したもの。"""
    return replace(
        current, **{name: getattr(DEFAULT_SETTINGS, name) for name in RULE_FIELDS}
    )


@dataclass(frozen=True)
class RulesEditView:
    """編集フォーム1枚分。"""

    frame: FrameView
    groups: tuple[RuleGroupView, ...]


def _edit_view(
    stored: Settings,
    values: Mapping[str, str],
    errors: Mapping[str, str],
) -> RulesEditView:
    return RulesEditView(
        frame=FrameView(Tab.SETTINGS, "入力", back_href="/system"),
        groups=tuple(
            RuleGroupView(
                title,
                tuple(
                    _item(r, stored, value=values.get(r.name, ""), error=errors.get(r.name))
                    for r in rules
                ),
            )
            for title, rules in _GROUPS
        ),
    )


def build_rules_edit(stored: Settings) -> RulesEditView:
    """GET 用。現在値をフォームの初期値に写す。"""
    values = {rule.name: _value_text(rule, getattr(stored, rule.name)) for rule in _RULES}
    return _edit_view(stored, values, {})


def build_rules_edit_from_raw(
    raw: Mapping[str, str],
    errors: Mapping[str, str],
    stored: Settings,
) -> RulesEditView:
    """検証 NG の再表示用。入力値をそのまま保持する（既定値の添え書きは保存済みの値で決める）。"""
    return _edit_view(stored, raw, errors)
