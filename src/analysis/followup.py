"""候補の答え合わせの計算（設計 docs/specs/2026-12-31-candidate-followup-design.md の 3・4・7 章）。

控えた候補が、その後に上がったか・S&P 500 に勝ったか・売りの決まりで売ったらどうだったかを出し、組ごとに集計する。
DB もファイルも読まない。先頭の import は標準ライブラリと `src.analysis` だけ（端末も集計の形を読む）。数は Fraction。
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from fractions import Fraction

from src.analysis.judgement import rank_int
from src.analysis.segments import Segment
from src.analysis.signals import SignalState, stop_line, timeout, trail_line

# 日数・組・売りの決まりのどれかを変えたら上げる（前の版の控えとは混ぜて数えない）
METHOD_VERSION = "followup-1"

HORIZONS = (21, 63, 126)  # 買った日から何取引日後を見るか
TOP_COUNT = 10  # `top` の数。設定の「候補を出す数」は毎日の処理から見えないので、既定の値に固定する
REPEAT_DAYS = 63  # 同じ銘柄を、この取引日がたつまで控え直さない


class Group(StrEnum):
    TOP = "top"
    ALL = "all"
    BREAKOUT = "breakout"
    GROWTH15 = "growth15"
    GROWTH25 = "growth25"


class Rule(StrEnum):
    NOW = "now"
    ONEIL = "oneil"


GROUPS: Mapping[Segment, tuple[Group, ...]] = {
    Segment.ROTATION: (Group.TOP, Group.ALL, Group.BREAKOUT, Group.GROWTH15, Group.GROWTH25),
    Segment.MULTIBAGGER: (Group.TOP, Group.ALL),
}
# 売上の伸びの組（設計 3-2）
_GROWTH_LINES = {Group.GROWTH15: Fraction(15, 100), Group.GROWTH25: Fraction(25, 100)}

# もみ合いを上に抜けた日（設計 3-1）
BASE_DAYS = 25
PRIOR_DAYS = 63
BREAKOUT_BARS = PRIOR_DAYS + BASE_DAYS + 1
_BASE_DEPTH = Fraction(15, 100)
_PRIOR_RISE = Fraction(20, 100)

# 比べる相手の売りの決まり（設計 4-3）。今の決まりの値は `Settings` から渡す
ONEIL_STOP_PCT = 8
_ONEIL_TAKE = Fraction(20, 100)
_ONEIL_FAST_DAYS = 15
_ONEIL_HOLD_DAYS = 40
ONEIL_LIMIT_DAYS = 120

_PERCENT = Fraction(1, 100)
_TENTH = Fraction(1, 10)


# ---------------------------------------------------------------------------
# 組
# ---------------------------------------------------------------------------


def is_breakout(closes: Sequence[Fraction]) -> bool:
    """`closes` は判定の日で終わる終値（古い順）。`BREAKOUT_BARS` 本に足りなければ False。"""
    if len(closes) < BREAKOUT_BARS:
        return False
    recent = closes[-BREAKOUT_BARS:]
    prior, base, last = recent[:PRIOR_DAYS], recent[PRIOR_DAYS:-1], recent[-1]
    top = max(base)
    return (
        min(base) >= top * (1 - _BASE_DEPTH)
        and last > top
        and base[0] >= min(prior) * (1 + _PRIOR_RISE)
    )


def rotation_extras(
    closes: Sequence[Fraction], revenue_growth: Fraction | None
) -> frozenset[Group]:
    """rotation の候補が入る、`top` と `all` のほかの組。"""
    found = {
        group
        for group, line in _GROWTH_LINES.items()
        if revenue_growth is not None and revenue_growth >= line
    }
    if is_breakout(closes):
        found.add(Group.BREAKOUT)
    return frozenset(found)


# ---------------------------------------------------------------------------
# 1 件の結果
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Move:
    """決めた日数の後の値動き。% は四捨五入の整数。上がった・勝ったは、丸める前の値で決める。"""

    pct: int
    spy: int
    up: bool
    beat: bool


@dataclass(frozen=True)
class Sale:
    """売りの決まりで売った 1 回。`pct` は往復の費用を引いた後。`spy` は同じ日数の S&P 500（費用なし）。"""

    pct: int
    spy: int
    plus: bool
    beat: bool
    days: int  # 買った日から売った日までの取引日


def move(closes: Sequence[Fraction | None], spy: Sequence[Fraction | None], days: int) -> Move | None:
    """`closes[0]` と `spy[0]` が買った日の終値。要る日の足が無ければ None（近い日で代えない）。"""
    found = _returns(closes, spy, days)
    if found is None:
        return None
    own, index = found
    return Move(_percent(own), _percent(index), up=own > 0, beat=own > index)


def _returns(
    closes: Sequence[Fraction | None], spy: Sequence[Fraction | None], days: int
) -> tuple[Fraction, Fraction] | None:
    if days >= len(closes) or days >= len(spy):
        return None
    start, end, index_start, index_end = closes[0], closes[days], spy[0], spy[days]
    if not start or not end or not index_start or not index_end:
        return None
    return end / start - 1, index_end / index_start - 1


def _percent(value: Fraction) -> int:
    return rank_int(value, step=_PERCENT)


@dataclass(frozen=True)
class NowRule:
    """今の売りの決まりの値（`Settings` の rotation の 3 つ）。"""

    stop_pct: int
    trail_pct: int
    limit_days: int


# 買った日の終値・買ってからの高値・その日の終値・買ってからの取引日 → 売るか
_Exit = Callable[[Fraction, Fraction, Fraction, int], bool]


def _now_exit(rule: NowRule) -> _Exit:
    def should_sell(buy: Fraction, high: Fraction, close: Fraction, held: int) -> bool:
        return SignalState.FIRED in (
            stop_line(close, buy, pct=rule.stop_pct).state,
            trail_line(close, high, pct=rule.trail_pct).state,
            timeout(held, limit=rule.limit_days).state,
        )

    return should_sell


def _oneil_exit() -> _Exit:
    fast = False

    def should_sell(buy: Fraction, high: Fraction, close: Fraction, held: int) -> bool:
        nonlocal fast
        if stop_line(close, buy, pct=ONEIL_STOP_PCT).state is SignalState.FIRED:
            return True
        if fast:
            return held >= _ONEIL_HOLD_DAYS
        if close >= buy * (1 + _ONEIL_TAKE):
            if held > _ONEIL_FAST_DAYS:
                return True
            fast = True
        return held >= ONEIL_LIMIT_DAYS

    return should_sell


def due_days(rule: Rule, now: NowRule) -> int:
    """結果をまとめて控える日（買った日から何取引日か）。早く売れた件も、この日まで控えない（設計 4-3）。"""
    return (now.limit_days if rule is Rule.NOW else ONEIL_LIMIT_DAYS) + 1


def sale(
    closes: Sequence[Fraction | None],
    spy: Sequence[Fraction | None],
    rule: Rule,
    *,
    now: NowRule,
    cost: Fraction,
) -> Sale | None:
    """終値で線を見て、当たった翌取引日の終値で売る。売るまでの間に足の無い日があれば None。"""
    should_sell = _now_exit(now) if rule is Rule.NOW else _oneil_exit()
    buy = closes[0] if closes else None
    if not buy:
        return None
    high = buy
    for held in range(1, due_days(rule, now)):
        close = closes[held] if held < len(closes) else None
        if not close:
            return None
        high = max(high, close)
        if should_sell(buy, high, close, held):
            found = _returns(closes, spy, held + 1)
            if found is None:
                return None
            own, index = found[0] - cost, found[1]
            return Sale(_percent(own), _percent(index), own > 0, own > index, held + 1)
    return None


# ---------------------------------------------------------------------------
# 控えと集計
# ---------------------------------------------------------------------------


class Missed(StrEnum):
    """足が取れず、結果を出せなかった（待っている件と分ける）。"""

    MISSED = "missed"


MISSED = Missed.MISSED


@dataclass(frozen=True)
class Entry:
    """控えた 1 件。結果の無い鍵は、まだ待っている。"""

    segment: Segment
    group: Group
    symbol: str
    cik: int
    day: date  # 判定の日。買うのは翌取引日の終値
    rank: int  # 条件がそろった銘柄の中の順位（1 から）
    rules_version: str  # 候補の決まりの版
    method: str = METHOD_VERSION
    moves: Mapping[int, Move | Missed] = field(default_factory=dict)
    sales: Mapping[Rule, Sale | Missed] = field(default_factory=dict)

    @property
    def key(self) -> tuple[str, ...]:
        """版も入れる: 決まりを替えた日に 2 回流すと、同じ日の件が前の版と今の版で 1 つずつできる。"""
        return (
            *(self.segment.value, self.group.value, self.symbol, self.day.isoformat()),
            *(self.rules_version, self.method),
        )


def rules_of(segment: Segment) -> tuple[Rule, ...]:
    """売りの決まりで売る枠は rotation だけ。"""
    return tuple(Rule) if segment is Segment.ROTATION else ()


@dataclass(frozen=True)
class MoveStats:
    """平均は 0.1% 刻みの整数。結果の出た件が無ければ None。"""

    done: int
    missed: int
    months: int  # 結果の出た件の、控えた月の数
    up: int
    beat: int
    mean: int | None
    spy: int | None


@dataclass(frozen=True)
class SaleStats:
    done: int
    missed: int
    months: int
    plus: int
    beat: int
    mean: int | None
    spy: int | None
    worst: int | None  # 悪いほうの 1 割は、この % 以下（整数の %）
    days: int | None  # 平均の取引日（四捨五入）
    full_months: int  # 控えた全部の件の結果が決まった月
    plus_months: int  # そのうち、1 回の平均がプラスの月


@dataclass(frozen=True)
class GroupStats:
    entries: int
    moves: Mapping[int, MoveStats]
    sales: Mapping[Rule, SaleStats]


@dataclass(frozen=True)
class Summary:
    method: str
    rules_version: str
    trade_date: date
    first_day: date | None  # 今の版で控え始めた日
    groups: Mapping[Segment, Mapping[Group, GroupStats]]


def _mean_tenths(values: Sequence[int]) -> int | None:
    """整数の % の平均を、0.1% 刻みの整数にする。"""
    return rank_int(Fraction(sum(values), len(values)), step=_TENTH) if values else None


def _month(entry: Entry) -> tuple[int, int]:
    return entry.day.year, entry.day.month


def _move_stats(entries: Sequence[Entry], days: int) -> MoveStats:
    done = [(e, r) for e in entries if isinstance(r := e.moves.get(days), Move)]
    return MoveStats(
        done=len(done),
        missed=sum(e.moves.get(days) is MISSED for e in entries),
        months=len({_month(e) for e, _ in done}),
        up=sum(r.up for _, r in done),
        beat=sum(r.beat for _, r in done),
        mean=_mean_tenths([r.pct for _, r in done]),
        spy=_mean_tenths([r.spy for _, r in done]),
    )


def _sale_stats(entries: Sequence[Entry], rule: Rule) -> SaleStats:
    done = [(e, r) for e in entries if isinstance(r := e.sales.get(rule), Sale)]
    months: dict[tuple[int, int], list[Entry]] = defaultdict(list)
    for entry in entries:
        months[_month(entry)].append(entry)
    full: list[int] = []  # 全部の件が決まった月の、% の合計
    for found in months.values():
        results = [e.sales.get(rule) for e in found]
        sold = [r.pct for r in results if isinstance(r, Sale)]
        if None not in results and sold:
            full.append(sum(sold))
    returns = sorted(r.pct for _, r in done)
    return SaleStats(
        done=len(done),
        missed=sum(e.sales.get(rule) is MISSED for e in entries),
        months=len({_month(e) for e, _ in done}),
        plus=sum(r.plus for _, r in done),
        beat=sum(r.beat for _, r in done),
        mean=_mean_tenths(returns),
        spy=_mean_tenths([r.spy for _, r in done]),
        worst=returns[(len(returns) + 9) // 10 - 1] if returns else None,
        days=rank_int(Fraction(sum(r.days for _, r in done), len(done)), step=Fraction(1))
        if done
        else None,
        full_months=len(full),
        plus_months=sum(total > 0 for total in full),
    )


def summarize(entries: Iterable[Entry], *, rules_version: str, trade_date: date) -> Summary:
    """今の候補の決まりと、今の計算の版で控えた件だけを数える（設計 7-1）。"""
    current = [e for e in entries if e.rules_version == rules_version and e.method == METHOD_VERSION]
    groups: dict[Segment, dict[Group, GroupStats]] = {}
    for segment, names in GROUPS.items():
        groups[segment] = {}
        for group in names:
            found = [e for e in current if e.segment is segment and e.group is group]
            groups[segment][group] = GroupStats(
                entries=len(found),
                moves={days: _move_stats(found, days) for days in HORIZONS},
                sales={rule: _sale_stats(found, rule) for rule in rules_of(segment)},
            )
    return Summary(
        method=METHOD_VERSION,
        rules_version=rules_version,
        trade_date=trade_date,
        first_day=min((e.day for e in current), default=None),
        groups=groups,
    )
