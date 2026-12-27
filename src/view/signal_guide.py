"""合図の説明の画面 `/signals/{kind}`（作り直し② C 部 Task 12。形は docs/design/2026-12-25-p4-parts.md の 3-9）。

決まり・理由・外れ・試した結果の文と、線の合図の図を作る。試した結果の数字は置き場③の `guides.json` から来る。
"""

from dataclasses import dataclass

from markupsafe import Markup

from src.analysis.signals import RULES_VERSION, SignalKind
from src.domain.labels import SIGNAL_KIND_LABEL
from src.domain.signal_guides import GUIDES, SignalGuide
from src.domain.types import Settings
from src.market.guide_numbers import Guides, GuideTrial
from src.view import format as fmt
from src.view.nav import FrameView, Tab
from src.view.sell_lines import guide_lines
from src.view.signal_text import rule_text

UNTESTED = "過去のデータでは確かめていません"
NOT_READ = "試した結果の数字を読めていません"
CHANGED_RULES = "決まりが変わったため、前の試しの数字は出していません"
DEFAULT_ONLY = "試した結果は、既定の値のときのものです"
AFTER_COST = "手数料を引いた後の値です。将来の成績を約束するものではありません"

_LIMIT_TEXT = {
    "survivors_only": "今も上場している銘柄だけで試したので、良く出る側に偏っています",
    "industry_data": "業種のまとまりの値動きで試したので、個別の銘柄より穏やかです",
    "bad_bars": "株価の誤りが結果に混ざっている可能性があります",
}
# 試した結果の数字が、どの設定値のときのものか（種別ごと）
_SETTINGS_OF = {
    SignalKind.STOP: ("rotation_stop_pct", "rotation_trail_pct"),
    SignalKind.TRAIL: ("rotation_stop_pct", "rotation_trail_pct"),
    SignalKind.TIMEOUT: ("rotation_timeout_days",),
    SignalKind.DRAWDOWN: ("multibagger_drawdown_pct",),
}


@dataclass(frozen=True)
class SignalGuideView:
    frame: FrameView
    title: str
    figure: Markup | None  # 線の合図だけ
    rule: str
    reason: str
    miss: str
    result_lines: tuple[str, ...]


def _pct(value: int) -> str:
    return f"{fmt.MINUS}{-value}%" if value < 0 else f"{value}%"


def _month(text: str) -> str:
    year, month = text.split("-")
    return f"{year} 年 {int(month)} 月"


def _value_lines(tested: str, trial: GuideTrial) -> tuple[str, ...]:
    v = trial.values
    if tested == "T6":
        return (
            f"線があるとき: 1 回の平均 {_pct(v['with_mean_pct'])}、"
            f"悪いほうの 5% は {_pct(v['with_bad_pct'])} 以下",
            f"線が無いとき: 1 回の平均 {_pct(v['without_mean_pct'])}、"
            f"悪いほうの 5% は {_pct(v['without_bad_pct'])} 以下",
        )
    if tested == "T1":
        return (
            f"{v['days']} 取引日で手放したとき: 1 回の平均 {_pct(v['mean_pct'])}、"
            f"悪いほうの 5% は {_pct(v['bad_pct'])} 以下",
        )
    alerts = (
        f"高値から {fmt.MINUS}{v['width_pct']}% の合図は、"
        f"持っている 10 年あたり {v['alerts_per_10_years']} 回"
    )
    if trial.count <= 0:
        return (alerts,)
    # 整数の % への四捨五入
    rate = (v["recovered"] * 200 + trial.count) // (2 * trial.count)
    return (alerts, f"12 か月のうちに元の高値へ戻したのは {rate}%")


def _result_lines(
    kind: SignalKind, guide: SignalGuide, settings: Settings, guides: Guides | None
) -> tuple[str, ...]:
    if guide.tested is None:
        return (guide.result or UNTESTED,)
    trial = None if guides is None else guides.trials.get(guide.tested)
    if guides is None or trial is None:
        return (NOT_READ,)
    if guides.rules_version != guide.rules_version or guide.rules_version != RULES_VERSION:
        return (CHANGED_RULES,)
    lines = [
        *_value_lines(guide.tested, trial),
        f"{_month(trial.from_month)}〜{_month(trial.to_month)} の {trial.count} 件で試しました",
        *(_LIMIT_TEXT[key] for key in trial.limits),
    ]
    default = Settings()
    if any(getattr(settings, name) != getattr(default, name) for name in _SETTINGS_OF[kind]):
        lines.append(DEFAULT_ONLY)
    if guide.tested in ("T1", "T6"):
        lines.append(AFTER_COST)
    return tuple(lines)


def build_signal_guide(
    kind: SignalKind, settings: Settings, guides: Guides | None
) -> SignalGuideView:
    guide = GUIDES[kind]
    title = SIGNAL_KIND_LABEL[kind]
    return SignalGuideView(
        frame=FrameView(Tab.RECORDS, "合図の説明", back_href="/"),
        title=title,
        figure=guide_lines(kind, settings),
        rule=rule_text(kind, settings),
        reason=guide.reason,
        miss=guide.miss,
        result_lines=_result_lines(kind, guide, settings, guides),
    )
