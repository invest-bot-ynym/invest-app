"""「入力」のタブの、システムの側（`/system`）。形は docs/design/2026-12-25-p4-parts.md の 3-8。

株の入力（`src/view/settings.py`）と分ける（2026-12-25 ynym）。ここに置くのは、線の値・データの状態・
変更履歴・AI の開き先・保存と端末だけ。数値・日時を文字列にするのはここ（と format.py）で、テンプレートは描くだけにする。
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date

from markupsafe import Markup

from src.analysis.segments import Segment
from src.domain.clock import today_jst
from src.domain.gauge import Cell
from src.domain.labels import SEGMENT_LABEL
from src.domain.types import Settings
from src.storage.rule_changes_repo import StoredRuleChange
from src.view import format as fmt
from src.view.ai_links_form import ai_links_line
from src.view.data_status import DataStatusView
from src.view.hero import HeroLine, HeroView, count_gauge
from src.view.nav import FrameView, InputHalf, Tab, input_halves
from src.view.rule_changes import RuleChangeRowView, build_rule_change_rows
from src.view.sections import LinkChipView
from src.view.sell_lines import rotation_lines
from src.view.settings_form import RuleGroupView, RuleItemView, build_rule_groups

_CELL_NAMES = ("株価", "決算", "候補")
_SAVED_TEXT = "保存しました"


@dataclass(frozen=True)
class RuleChangesSectionView:
    """変更の記録（全件）。0件でも節は出す。

    ここは「調べに来る場所」なので、節が消えると探しに来た人が「機能が無い」と読んでしまう。
    """

    rows: tuple[RuleChangeRowView, ...]
    empty_text: str | None
    error_text: str | None = None


@dataclass(frozen=True)
class SystemView:
    frame: FrameView
    halves: tuple[LinkChipView, ...]
    hero: HeroView
    rule_groups: tuple[RuleGroupView, ...]
    figure: Markup  # rotation の売りの線の図
    line_text: str  # 「今は −5%・−10%・60 取引日」
    line_changed: str  # 既定と違う線の値
    review_title: str
    review_rows: tuple[RuleItemView, ...]  # 説明の画面がある決まり
    review_facts: tuple[RuleItemView, ...]
    other_groups: tuple[RuleGroupView, ...]
    changes: RuleChangesSectionView
    ai_links_line: str  # AI の開き先（今どこが開くか）
    saved_text: str | None = None


def _changes_section(
    stored: tuple[StoredRuleChange, ...] | None, today: date
) -> RuleChangesSectionView:
    if stored is None:
        return RuleChangesSectionView(
            rows=(),
            empty_text=None,
            error_text="変更の記録を読み込めませんでした。",
        )
    return RuleChangesSectionView(
        rows=build_rule_change_rows(stored, today=today),
        empty_text=None if stored else "まだ記録はありません。",
    )


def _cell(day: date | None, old: bool) -> Cell:
    if day is None:
        return Cell.WAIT
    return Cell.OFF if old else Cell.CLEAR


def _hero(
    data: DataStatusView | None, price_day: date | None, expected_day: date | None, today: date
) -> HeroView:
    """区画 3 つ＝株価・決算・候補のデータ。決算と候補が古いかは `data_status.py` の知らせの決め方に合わせ、
    株価は `expected_day`（足が確定しているはずの最新の取引日）より前なら古い。

    PC のサーバー（`data` が None）では、決算と候補の状態は分からないので、株価の区画だけにする。
    """
    sec_day = None if data is None else data.sec_day
    candidate_day = None if data is None else data.prices_day
    old_price = price_day is not None and expected_day is not None and price_day < expected_day
    cells = [_cell(price_day, old_price)]
    if data is not None:
        # 公開データは読めている。どの日の提出分までか（sec_day）が分からないだけでは、読めないと言わない
        cells.append(Cell.OFF if data.old_sec else Cell.CLEAR)
        cells.append(Cell.WAIT if data.unread else _cell(candidate_day, data.old_prices))
    names = _CELL_NAMES[: len(cells)]

    dates = {
        name: f"{name} {fmt.short_day(day, today=today)}"
        for name, day in zip(_CELL_NAMES, (price_day, sec_day, candidate_day), strict=True)
        if day is not None
    }
    if Cell.OFF in cells:
        symbol, word = "!", "古いデータあり"
        old = names[cells.index(Cell.OFF)]
        sentence = dates.pop(old, f"{old}のデータが古いままです")
    elif Cell.WAIT in cells:
        symbol, word = "?", "読めないデータあり"
        unread = [name for name, cell in zip(names, cells, strict=True) if cell is Cell.WAIT]
        sentence = f"{'・'.join(unread)}のデータを読めません"
    else:
        symbol, word = "－", "データ最新"
        sentence = dates.pop(names[0])
    # 主役の文に出した物のほかの日付（いつまでのデータか）
    dated = "　".join(dates.values())
    return HeroView(
        view="close",
        title=f"システム　{word}",
        gauges=(count_gauge(cells, names=names),),
        symbol=symbol,
        word=word,
        is_alert=symbol == "!",
        sentence=sentence,
        lines=(HeroLine(dated, kind="sub"),) if dated else (),
        is_part=True,
    )


def build_system(
    stored: Settings,
    *,
    rule_changes: tuple[StoredRuleChange, ...] | None = (),
    price_day: date | None = None,
    expected_day: date | None = None,
    data_status: DataStatusView | None = None,
    is_saved: bool = False,
    ai_links: Mapping[str, str] | None = None,
    today: date | None = None,
) -> SystemView:
    """`rule_changes` の None は「記録を読めない」、`data_status` の None は「PC のサーバー」。"""
    groups = build_rule_groups(stored)
    by_title = {group.title: group for group in groups}
    rotation = by_title[SEGMENT_LABEL[Segment.ROTATION]]
    multibagger = by_title[SEGMENT_LABEL[Segment.MULTIBAGGER]]
    changed = [f"{item.label}は{item.default_text}" for item in rotation.items if item.default_text]
    day = today or today_jst()
    return SystemView(
        frame=FrameView(Tab.SETTINGS, "入力", has_hero=True),
        halves=input_halves(InputHalf.SYSTEM),
        hero=_hero(data_status, price_day, expected_day, day),
        rule_groups=groups,
        figure=rotation_lines(stored),
        line_text=(
            f"今は {fmt.MINUS}{stored.rotation_stop_pct}%・{fmt.MINUS}{stored.rotation_trail_pct}%・"
            f"{stored.rotation_timeout_days} 取引日"
        ),
        line_changed="、".join(changed),
        review_title=multibagger.title,
        review_rows=tuple(item for item in multibagger.items if item.guide_href),
        review_facts=tuple(item for item in multibagger.items if not item.guide_href),
        other_groups=tuple(group for group in groups if group not in (rotation, multibagger)),
        changes=_changes_section(rule_changes, day),
        ai_links_line=ai_links_line(ai_links or {}),
        saved_text=_SAVED_TEXT if is_saved else None,
    )
