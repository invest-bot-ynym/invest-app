"""候補の答え合わせの表示用データ（成績の画面の節と、候補の画面の 1 行）。

設計 docs/specs/2026-12-31-candidate-followup-design.md の 8 章。集計は `src/analysis/followup.py` が作り、
ここは文にするだけ。過ぎた結果だけを書き、「上がる」「買うべき」とは書かない。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction

from src.analysis.followup import (
    HORIZONS,
    ONEIL_LIMIT_DAYS,
    ONEIL_STOP_PCT,
    REPEAT_DAYS,
    Group,
    GroupStats,
    MoveStats,
    Rule,
    SaleStats,
    Summary,
)
from src.analysis.segments import Segment
from src.domain.labels import SEGMENT_LABEL
from src.domain.types import DEFAULT_SETTINGS as _RULES
from src.market.us_market_calendar import trading_days
from src.view import format as fmt
from src.view.scale import PairRowView, bars

# 割合を読んでよい線（設計 7-1）。どちらかに届くまでは「まだ少ない」と付ける
MIN_RESULTS = 100
MIN_MONTHS = 6

FEW_TEXT = "? まだ少ない"
NO_DATA_TEXT = "? データ不足　答え合わせの数字をまだ読み込めていません"
NOT_STARTED_TEXT = "まだ記録していません。次の毎日の更新から記録を始めます"
NO_RESULT_TEXT = "結果はまだありません"

_HORIZON_NAME = {21: "1 か月後", 63: "3 か月後", 126: "6 か月後"}
_LINE_HORIZONS = (63, 21)  # 候補の画面の 1 行に使う日数。先に結果のあるほう
_GROUP_NAME = {
    Group.TOP: "上位 10",
    Group.ALL: "条件がそろった全部",
    Group.BREAKOUT: "もみ合いを上に抜けた日の銘柄",
    Group.GROWTH15: "売上の伸び 15% 以上",
    Group.GROWTH25: "売上の伸び 25% 以上",
}
_LATER = "これから"
# 毎日の処理は個人の設定を知らないので、いつも既定の値で数えている
_COST_TEXT = f"{Decimal(2 * _RULES.trade_cost_milli_pct) / 1000:.2f}%"
_NOTES = (
    "候補に入った翌取引日の終値で買ったとして数えます。配当は含めません",
    f"同じ銘柄は、{REPEAT_DAYS} 取引日たつまで新しく数えません",
    f"売りの決まりは、買値から {_RULES.rotation_stop_pct}% 下がる・"
    f"買った後の高値から {_RULES.rotation_trail_pct}% 下がる・{_RULES.rotation_timeout_days} 取引日たつ、"
    f"のどれか早いもので売ります。手数料は往復 {_COST_TEXT} を引いています",
    f"オニール（成長株の投資家）の決まりは、買値から {ONEIL_STOP_PCT}% 下がる・"
    "20% 上がる（3 週間以内に届いたら 8 週間まで持つ）・"
    f"{ONEIL_LIMIT_DAYS} 取引日たつ、のどれか早いもので売ります",
    f"結果が {MIN_RESULTS} 件かつ {MIN_MONTHS} か月ぶんに届くまでは「まだ少ない」と付けます",
)


@dataclass(frozen=True)
class SegmentFollowupView:
    name: str
    count_text: str
    waiting_text: str | None  # 結果がまだ 1 件も無いとき
    few_text: str | None
    sale_text: str | None  # 売りの決まりで売った結果（rotation だけ）
    sale_note: str | None
    pair: tuple[PairRowView, ...]
    other_rule_text: str | None
    rows: tuple[tuple[str, str], ...]  # 日数ごとの（名前, 値）


@dataclass(frozen=True)
class GroupLineView:
    name: str
    lines: tuple[str, ...]


@dataclass(frozen=True)
class FollowupView:
    problem_text: str | None
    segments: tuple[SegmentFollowupView, ...] = ()
    groups: tuple[GroupLineView, ...] = ()
    notes: tuple[str, ...] = _NOTES


def _tenths(value: int | None) -> str:
    """0.1% 刻みの整数 → 「+1.2%」。"""
    return "データ不足" if value is None else fmt.signed_percent(Decimal(value) / 10)


def _missed(stats: MoveStats | SaleStats) -> str:
    """株価を取れなかった件（買収・上場廃止など）は、黙って除かない。"""
    return f"・株価を取れなかった {stats.missed} 件" if stats.missed else ""


def _average(stats: MoveStats | SaleStats) -> str:
    return f"・平均 {_tenths(stats.mean)}（S&P 500 の平均 {_tenths(stats.spy)}）" if stats.done else ""


def _is_few(stats: MoveStats | SaleStats) -> bool:
    return stats.done < MIN_RESULTS or stats.months < MIN_MONTHS


def _few_text(stats: GroupStats) -> str | None:
    """出している割合のうち 1 つでも線に届いていなければ付ける（長い日数ほど、後から件数がたまる）。"""
    items: list[MoveStats | SaleStats] = [*stats.moves.values(), *stats.sales.values()]
    return FEW_TEXT if any(item.done and _is_few(item) for item in items) else None


def _first_result_day(first_day: date) -> date:
    """最初の結果（いちばん短い日数）が出る日。買うのは控えた日の次の取引日。"""
    return trading_days(first_day, first_day + timedelta(days=60))[HORIZONS[0]]


def _waiting_text(summary: Summary, today: date) -> str:
    if summary.first_day is None:
        return NOT_STARTED_TEXT
    day = _first_result_day(summary.first_day)
    if day < today:  # この枠だけ、後から記録し始めた・まだ 1 件も無いとき
        return NO_RESULT_TEXT
    return f"答え合わせは {fmt.short_day(day, today=today)}ごろから出ます"


def _has_result(stats: GroupStats) -> bool:
    return any(item.done or item.missed for item in stats.moves.values()) or any(
        item.done or item.missed for item in stats.sales.values()
    )


def _move_value(stats: MoveStats) -> str:
    if not stats.done:
        return _missed(stats).lstrip("・") or _LATER
    return f"上がった {stats.up}/{stats.done}・勝った {stats.beat}/{stats.done}{_missed(stats)}"


def _sale_text(stats: SaleStats) -> str:
    if not stats.done:
        return _missed(stats).lstrip("・")
    return f"プラスで終わった {stats.plus}/{stats.done}{_missed(stats)}"


def _worst(stats: SaleStats) -> str:
    return "データ不足" if stats.worst is None else fmt.signed_percent(Decimal(stats.worst))


def _segment(segment: Segment, summary: Summary, today: date) -> SegmentFollowupView:
    stats = summary.groups[segment][Group.TOP]
    waiting = None if _has_result(stats) else _waiting_text(summary, today)
    now, other = stats.sales.get(Rule.NOW), stats.sales.get(Rule.ONEIL)
    sale_text = sale_note = other_text = None
    pair: tuple[PairRowView, ...] = ()
    if now is not None and (now.done or now.missed):
        sale_text = _sale_text(now)
        months = f"{now.plus_months}/{now.full_months}" if now.full_months else _LATER
        if now.done:
            sale_note = (
                f"プラスの月 {months}・悪いほうの 1 割は {_worst(now)} 以下・売るまで平均 {now.days} 取引日"
            )
            pair = bars(
                (
                    ("候補", None if now.mean is None else Fraction(now.mean), _tenths(now.mean), True),
                    ("S&P 500", None if now.spy is None else Fraction(now.spy), _tenths(now.spy), False),
                )
            )
    if other is not None and (other.done or other.missed):
        other_text = f"オニールの決まりなら、{_sale_text(other)}{_average(other)}"
    return SegmentFollowupView(
        name=SEGMENT_LABEL[segment],
        count_text=f"上位 10 から記録した {stats.entries} 件",
        waiting_text=waiting,
        few_text=_few_text(stats),
        sale_text=sale_text,
        sale_note=sale_note,
        pair=pair,
        other_rule_text=other_text,
        rows=()
        if waiting
        else tuple((_HORIZON_NAME[days], _move_value(stats.moves[days])) for days in HORIZONS),
    )


def _group_lines(stats: GroupStats) -> tuple[str, ...]:
    few = _few_text(stats)
    lines = [f"記録した {stats.entries} 件{f'　{few}' if few else ''}"]
    for days in HORIZONS:
        moved = stats.moves[days]
        if moved.done or moved.missed:
            lines.append(f"{_HORIZON_NAME[days]}: {_move_value(moved)}{_average(moved)}")
    for rule, name in ((Rule.NOW, "売りの決まり"), (Rule.ONEIL, "オニールの決まり")):
        sold = stats.sales.get(rule)
        if sold is not None and (sold.done or sold.missed):
            lines.append(f"{name}: {_sale_text(sold)}{_average(sold)}")
    return tuple(lines)


def build_followup(summary: Summary | None, *, today: date) -> FollowupView:
    """成績の画面の節。集計を読めていなければ、その 1 文だけ。"""
    if summary is None:
        return FollowupView(problem_text=NO_DATA_TEXT)
    return FollowupView(
        problem_text=None,
        segments=tuple(_segment(segment, summary, today) for segment in summary.groups),
        groups=tuple(
            GroupLineView(f"{SEGMENT_LABEL[segment]}　{_GROUP_NAME[group]}", _group_lines(stats))
            for segment, groups in summary.groups.items()
            for group, stats in groups.items()
        ),
    )


def followup_line(summary: Summary | None, segment: Segment, *, today: date) -> str | None:
    """候補の画面の板の 1 行。答え合わせをしない枠（core）は None。"""
    if summary is None:
        return None if segment is Segment.CORE else NO_DATA_TEXT
    if segment not in summary.groups:
        return None
    moves = summary.groups[segment][Group.TOP].moves
    used = next((days for days in _LINE_HORIZONS if moves[days].done), None)
    if used is None:
        text = _waiting_text(summary, today)
    else:
        text = (
            f"{f'{FEW_TEXT}: ' if _is_few(moves[used]) else ''}上位 10 に入った銘柄のうち、"
            f"{_HORIZON_NAME[used]}に上がったのは {moves[used].done} 件中 {moves[used].up} 件"
        )
    for days in _LINE_HORIZONS:
        if moves[days].missed:
            name = "" if days == used else f"{_HORIZON_NAME[days]}に"
            text += f"・{name}株価を取れなかった {moves[days].missed} 件"
    return text
