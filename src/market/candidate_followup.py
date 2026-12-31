"""候補の答え合わせの控えと集計のファイル（置き場③の `followup.json.gz` と `followup-summary.json`）。

設計 docs/specs/2026-12-31-candidate-followup-design.md の 3〜7 章。計算の式は `src/analysis/followup.py`。
控えは毎日の処理だけが読み書きし、端末は集計だけを読む。

⚠ 置き場③は毎日 1 コミットに付け替えるので、控えを 1 回でも落とすと戻せない（6-1）。前の控えが読めない・
計算が失敗したときは、前のバイト列のまま引き継ぐ。push の前に `verify_followup` で確かめる。
⚠ 入れるのは丸めた整数の % と真偽だけ。株価・終値・丸めていない比率は入れない。
⚠ 端末も読むので、先頭の import は標準ライブラリ・`src.analysis`・`candidate_overlay` だけ。
"""

from __future__ import annotations

import gzip
import logging
import sys
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import asdict, replace
from datetime import UTC, date, datetime
from fractions import Fraction
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

from src.analysis.candidates import CANDIDATES_VERSION, CandidateState
from src.analysis.followup import (
    GROUPS,
    HORIZONS,
    METHOD_VERSION,
    MISSED,
    REPEAT_DAYS,
    TOP_COUNT,
    Entry,
    Group,
    GroupStats,
    Missed,
    Move,
    MoveStats,
    NowRule,
    Rule,
    Sale,
    SaleStats,
    Summary,
    due_days,
    move,
    rules_of,
    sale,
    summarize,
)
from src.analysis.judgement import RANK_LIMIT
from src.analysis.segments import Segment
from src.market.candidate_overlay import (
    MAX_CIK,
    MAX_OVERLAY_ROWS,
    CandidateSet,
    OverlayError,
    as_bytes,
    canonical,
    checked_date,
    checked_fields,
    checked_int,
    checked_symbol,
    checked_version,
    decompress,
    loads,
)

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from src.market.signal_inputs import SeriesBars

FOLLOWUP_FORMAT = 1
FOLLOWUP_NAME = "followup.json.gz"
SUMMARY_NAME = "followup-summary.json"
MAX_ENTRIES = 20_000
MAX_SUMMARY_BYTES = 64 * 1024
KEEP_YEARS = 3
EXTRA_SERIES = 5  # 結果を出すためだけに足して取る系列の、1 日の上限（設計 5 章）
RETRY_DAYS = 10  # 結果の日を過ぎてから、足が取れるのを待つ取引日
INDEX_RETRY_DAYS = 63  # S&P 500 の足が抜けているとき。終わりを決めないと、足して取る枠を占め続ける

_WHAT = "答え合わせの控え"
_WHAT_SUMMARY = "答え合わせの集計"
_BODY_KEYS = frozenset({"format", "trade_date", "entries"})
_ENTRY_KEYS = frozenset(
    {"segment", "group", "symbol", "cik", "day", "rank", "rules", "method", "moves", "sales"}
)
_SUMMARY_KEYS = frozenset({"format", "method", "rules", "trade_date", "first_day", "groups"})
_MAX_DAYS = 999

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 控えのファイル
# ---------------------------------------------------------------------------


def _checked_bool(value: object, name: str) -> bool:
    if not isinstance(value, bool):
        raise OverlayError(f"{name} が真偽でない")
    return value


def _checked_list(value: object, size: int, name: str) -> list[object]:
    if not isinstance(value, list) or len(value) != size:
        raise OverlayError(f"{name} が {size} 個の並びでない")
    return value


def _percent(value: object, name: str) -> int:
    return checked_int(value, -RANK_LIMIT, RANK_LIMIT, name)


def _checked_move(raw: object) -> Move | Missed:
    if raw == MISSED.value:
        return MISSED
    pct, spy, up, beat = _checked_list(raw, 4, "moves")
    return Move(
        _percent(pct, "pct"), _percent(spy, "spy"), _checked_bool(up, "up"), _checked_bool(beat, "beat")
    )


def _checked_sale(raw: object) -> Sale | Missed:
    if raw == MISSED.value:
        return MISSED
    pct, spy, plus, beat, days = _checked_list(raw, 5, "sales")
    return Sale(
        _percent(pct, "pct"),
        _percent(spy, "spy"),
        _checked_bool(plus, "plus"),
        _checked_bool(beat, "beat"),
        checked_int(days, 1, _MAX_DAYS, "days"),
    )


def _checked_groups(raw: object) -> tuple[Segment, Group]:
    body = _checked_list(raw, 2, "枠と組")
    for segment, groups in GROUPS.items():
        for group in groups:
            if body == [segment.value, group.value]:
                return segment, group
    raise OverlayError("枠と組の組み合わせが、決めた表に無い")


def _checked_entry(raw: object) -> Entry:
    body = checked_fields(raw, _ENTRY_KEYS, _WHAT)
    segment, group = _checked_groups([body["segment"], body["group"]])
    moves, sales = body["moves"], body["sales"]
    if not isinstance(moves, dict) or not set(moves) <= {str(days) for days in HORIZONS}:
        raise OverlayError("moves の日数が、決めた表と違う")
    if not isinstance(sales, dict) or not set(sales) <= {rule.value for rule in rules_of(segment)}:
        raise OverlayError("sales の決まりが、決めた表と違う")
    return Entry(
        segment=segment,
        group=group,
        symbol=checked_symbol(body["symbol"]),
        cik=checked_int(body["cik"], 1, MAX_CIK, "cik"),
        day=checked_date(body["day"], "day"),
        rank=checked_int(body["rank"], 1, MAX_OVERLAY_ROWS, "rank"),
        rules_version=checked_version(body["rules"], "rules"),
        method=checked_version(body["method"], "method"),
        moves={int(days): _checked_move(value) for days, value in moves.items()},
        sales={Rule(rule): _checked_sale(value) for rule, value in sales.items()},
    )


def parse_followup(data: bytes | bytearray | memoryview) -> tuple[date, tuple[Entry, ...]]:
    """（最後に計算した取引日, 控え）。外れたら `OverlayError`。"""
    body = checked_fields(loads(decompress(data, _WHAT), _WHAT), _BODY_KEYS, _WHAT)
    if type(body["format"]) is not int or body["format"] != FOLLOWUP_FORMAT:
        raise OverlayError(f"{_WHAT}の format が読める番号でない")
    rows = body["entries"]
    if not isinstance(rows, list) or len(rows) > MAX_ENTRIES:
        raise OverlayError(f"{_WHAT}が {MAX_ENTRIES} 件までの配列でない")
    trade_date = checked_date(body["trade_date"], "trade_date")
    if trade_date > datetime.now(UTC).date():
        # 通すと、どの件も「3 年を過ぎた」ことになり、行の消えた控えが push の前の確かめを通る
        raise OverlayError(f"{_WHAT}の trade_date が未来")
    entries = tuple(_checked_entry(raw) for raw in rows)
    if len({entry.key for entry in entries}) != len(entries):
        raise OverlayError(f"{_WHAT}に同じ件が 2 回ある")
    if any(entry.day > trade_date for entry in entries):
        raise OverlayError(f"{_WHAT}に、計算した日より後の件がある")
    return trade_date, entries


def _result_body(found: Move | Sale | Missed) -> object:
    if isinstance(found, Missed):
        return found.value
    if isinstance(found, Move):
        return [found.pct, found.spy, found.up, found.beat]
    return [found.pct, found.spy, found.plus, found.beat, found.days]


def followup_bytes(trade_date: date, entries: Iterable[Entry]) -> bytes:
    """正規の JSON を `gzip(mtime=0)` にする（同じ控えから同じバイト列）。"""
    body = {
        "format": FOLLOWUP_FORMAT,
        "trade_date": trade_date.isoformat(),
        "entries": [
            {
                "segment": entry.segment.value,
                "group": entry.group.value,
                "symbol": entry.symbol,
                "cik": entry.cik,
                "day": entry.day.isoformat(),
                "rank": entry.rank,
                "rules": entry.rules_version,
                "method": entry.method,
                "moves": {str(days): _result_body(found) for days, found in entry.moves.items()},
                "sales": {rule.value: _result_body(found) for rule, found in entry.sales.items()},
            }
            for entry in sorted(entries, key=lambda e: (e.day, e.key))
        ],
    }
    data = gzip.compress(canonical(body), compresslevel=9, mtime=0)
    parse_followup(data)  # 作ったものが、読む側の検査を通ることを確かめる
    return data


# ---------------------------------------------------------------------------
# 集計のファイル（端末が読む。銘柄は入れない）
# ---------------------------------------------------------------------------


def _count(value: object, name: str) -> int:
    return checked_int(value, 0, MAX_ENTRIES, name)


def _optional(value: object, name: str, limit: int = RANK_LIMIT * 10) -> int | None:
    return None if value is None else checked_int(value, -limit, limit, name)


_PARTS = ("months", "up", "beat", "plus", "plus_months")  # 結果の件数を超えない内訳
_COUNTS = frozenset({"done", "missed", "full_months", *_PARTS})


def _checked_stats[T: (MoveStats, SaleStats)](raw: object, kind: type[T]) -> T:
    body = checked_fields(raw, frozenset(kind.__dataclass_fields__), _WHAT_SUMMARY)
    counts = {name: _count(value, name) for name, value in body.items() if name in _COUNTS}
    values = {name: _optional(value, name) for name, value in body.items() if name not in _COUNTS}
    if any((value is None) is not (counts["done"] == 0) for value in values.values()):
        raise OverlayError("結果の件数と平均が合わない")
    if any(counts.get(name, 0) > counts["done"] for name in _PARTS):
        raise OverlayError("内訳が、結果の件数を超える")
    return kind(**counts, **values)  # type: ignore[arg-type]  # 欄の名前と型は上で確かめた


def _checked_group_stats(raw: object, segment: Segment) -> GroupStats:
    body = checked_fields(raw, frozenset({"entries", "moves", "sales"}), _WHAT_SUMMARY)
    moves = checked_fields(body["moves"], frozenset(str(days) for days in HORIZONS), "moves")
    sales = checked_fields(body["sales"], frozenset(rule.value for rule in rules_of(segment)), "sales")
    return GroupStats(
        entries=_count(body["entries"], "entries"),
        moves={days: _checked_stats(moves[str(days)], MoveStats) for days in HORIZONS},
        sales={rule: _checked_stats(sales[rule.value], SaleStats) for rule in rules_of(segment)},
    )


def parse_summary(data: bytes | bytearray | memoryview) -> Summary:
    """集計を検査して読む。外れたら `OverlayError`。"""
    raw = as_bytes(data, _WHAT_SUMMARY)
    if len(raw) > MAX_SUMMARY_BYTES:
        raise OverlayError(f"{_WHAT_SUMMARY}が {MAX_SUMMARY_BYTES} バイトを超える")
    body = checked_fields(loads(raw, _WHAT_SUMMARY), _SUMMARY_KEYS, _WHAT_SUMMARY)
    if type(body["format"]) is not int or body["format"] != FOLLOWUP_FORMAT:
        raise OverlayError(f"{_WHAT_SUMMARY}の format が読める番号でない")
    if body["method"] != METHOD_VERSION:
        raise OverlayError(f"{_WHAT_SUMMARY}の計算の版が違う")
    groups = checked_fields(body["groups"], frozenset(s.value for s in GROUPS), "groups")
    trade_date = checked_date(body["trade_date"], "trade_date")
    first_day = None if body["first_day"] is None else checked_date(body["first_day"], "first_day")
    if first_day is not None and first_day > trade_date:
        raise OverlayError("first_day が trade_date より後")
    return Summary(
        method=METHOD_VERSION,
        rules_version=checked_version(body["rules"], "rules"),
        trade_date=trade_date,
        first_day=first_day,
        groups={
            segment: {
                group: _checked_group_stats(found[group.value], segment) for group in names
            }
            for segment, names in GROUPS.items()
            for found in [
                checked_fields(groups[segment.value], frozenset(g.value for g in names), "groups")
            ]
        },
    )


def summary_bytes(summary: Summary) -> bytes:
    body = {
        "format": FOLLOWUP_FORMAT,
        "method": summary.method,
        "rules": summary.rules_version,
        "trade_date": summary.trade_date.isoformat(),
        "first_day": None if summary.first_day is None else summary.first_day.isoformat(),
        "groups": {
            segment.value: {
                group.value: {
                    "entries": stats.entries,
                    "moves": {str(days): asdict(found) for days, found in stats.moves.items()},
                    "sales": {rule.value: asdict(found) for rule, found in stats.sales.items()},
                }
                for group, stats in groups.items()
            }
            for segment, groups in summary.groups.items()
        },
    }
    data = canonical(body)
    parse_summary(data)
    return data


# ---------------------------------------------------------------------------
# 控えを足す・結果を出す
# ---------------------------------------------------------------------------


@lru_cache(maxsize=1024)
def _days_after(day: date, through: date) -> tuple[date, ...]:
    """`day` より後の取引日。先頭（0 番目）が買った日。"""
    from src.market.us_market_calendar import trading_days

    return trading_days(day, through)


def add_entries(entries: Sequence[Entry], candidates: CandidateSet) -> tuple[Entry, ...]:
    """今日の候補を控える。同じ枠・組・銘柄は、前に控えてから `REPEAT_DAYS` 取引日たつまで足さない。"""
    day = candidates.trade_date
    last: dict[tuple[Segment, Group, str], date] = {}
    for entry in entries:
        if (entry.rules_version, entry.method) == (CANDIDATES_VERSION, METHOD_VERSION):
            key = (entry.segment, entry.group, entry.symbol)
            last[key] = max(entry.day, last.get(key, entry.day))
    added = list(entries)
    for segment in GROUPS:
        rows = [
            row
            for row in candidates.rows  # 並べた順
            if row.segment == segment.value and row.state == CandidateState.QUALIFIED.value
        ]
        for rank, row in enumerate(rows, start=1):
            joined = {Group.ALL, *candidates.extras.get(row.symbol, ())} & set(GROUPS[segment])
            if rank <= TOP_COUNT:
                joined.add(Group.TOP)
            for group in sorted(joined):
                before = last.get((segment, group, row.symbol))
                if before is not None and len(_days_after(before, day)) < REPEAT_DAYS:
                    continue
                if len(added) >= MAX_ENTRIES:
                    print(f"警告: {_WHAT}が {MAX_ENTRIES} 件に達したので、足しません", file=sys.stderr)
                    return tuple(added)
                added.append(
                    Entry(segment, group, row.symbol, row.cik, day, rank, CANDIDATES_VERSION)
                )
    return tuple(added)


def _is_expired(entry: Entry, trade_date: date) -> bool:
    """`KEEP_YEARS` 年を過ぎた件（2 月 29 日の境目は 28 日にする）。"""
    year = trade_date.year - KEEP_YEARS
    try:
        limit = trade_date.replace(year=year)
    except ValueError:
        limit = trade_date.replace(year=year, day=28)
    return entry.day < limit


def _due(entry: Entry, now: NowRule) -> Iterator[tuple[int | Rule, int]]:
    """まだ結果の無い（日数か売りの決まり, 買った日から何取引日で結果が出るか）。"""
    if entry.method != METHOD_VERSION:
        return
    for days in HORIZONS:
        if days not in entry.moves:
            yield days, days
    for rule in rules_of(entry.segment):
        if rule not in entry.sales:
            yield rule, due_days(rule, now)


def due_symbols(entries: Iterable[Entry], day: date) -> tuple[tuple[str, int], ...]:
    """`day` までに結果の日が来ていて、まだ出ていない（銘柄, CIK）。結果の日の古い順。"""
    now, _ = _sell_rule()
    first: dict[tuple[str, int], date] = {}
    for entry in entries:
        after = _days_after(entry.day, day)
        for _, offset in _due(entry, now):
            if offset < len(after):
                key = (entry.symbol, entry.cik)
                first[key] = min(after[offset], first.get(key, after[offset]))
    return tuple(sorted(first, key=lambda key: (first[key], key)))


def _sell_rule() -> tuple[NowRule, Fraction]:
    """今の売りの決まりと、往復の費用（`Settings` の既定。個人の設定は毎日の処理から見えない）。"""
    from src.domain.types import DEFAULT_SETTINGS as s

    rule = NowRule(s.rotation_stop_pct, s.rotation_trail_pct, s.rotation_timeout_days)
    return rule, Fraction(2 * s.trade_cost_milli_pct, 100_000)


# 銘柄と CIK → （この回で足を取りに行ったか・取れないと分かっているか, 足）
Bars = Callable[[str, int], "tuple[bool, SeriesBars | None]"]


def settle(
    entries: Iterable[Entry], *, day: date, index: SeriesBars, bars_of: Bars
) -> tuple[Entry, ...]:
    """結果の日が来た件の結果を出す。

    足が足りなければ待ち、取りに行ったのに `RETRY_DAYS` 取引日を過ぎても出せない件は「取れなかった」にする。
    取る数の上限で取りに行けていない件は、待ったままにする。S&P 500 の足が抜けている間は、長く待つ。
    """
    now, cost = _sell_rule()
    index_from = min(index.splits, default=day)  # これより前の日は、抜けではなく、取った本数の外
    result = []
    for entry in entries:
        after = _days_after(entry.day, day)
        due = [(key, offset) for key, offset in _due(entry, now) if offset < len(after)]
        if not due:
            result.append(entry)
            continue
        tried, bars = bars_of(entry.symbol, entry.cik)
        closes = [None if bars is None else bars.splits.get(d) for d in after]
        spy = [index.splits.get(d) for d in after]
        moves, sales = dict(entry.moves), dict(entry.sales)
        for key, offset in due:
            needed = after[: offset + 1] if isinstance(key, Rule) else (after[0], after[offset])
            index_hole = any(d >= index_from and not index.splits.get(d) for d in needed)
            wait = INDEX_RETRY_DAYS if index_hole else RETRY_DAYS
            given_up = tried and len(after) - 1 - offset >= wait
            if isinstance(key, Rule):
                sold = sale(closes, spy, key, now=now, cost=cost)
                if sold is not None or given_up:
                    sales[key] = MISSED if sold is None else sold
            else:
                moved = move(closes, spy, key)
                if moved is not None or given_up:
                    moves[key] = MISSED if moved is None else moved
        result.append(replace(entry, moves=moves, sales=sales))
    return tuple(result)


def _run_bars(session: Session, run_id: int, outputsize: int) -> Bars:
    """最新の価格 run の足。securities から消えた・別の会社に替わった銘柄は、取れないと分かっている扱い。"""
    from sqlalchemy import select

    from src.market.signal_inputs import load_bars
    from src.storage.models import PriceSelection, Security

    tried = set(
        session.scalars(
            select(PriceSelection.symbol).where(
                PriceSelection.price_run_id == run_id,
                PriceSelection.status.in_(("selected", "fetch_failed")),
            )
        )
    )
    cache: dict[tuple[str, int], tuple[bool, SeriesBars | None]] = {}

    def find(symbol: str, cik: int) -> tuple[bool, SeriesBars | None]:
        if (symbol, cik) not in cache:
            security_id = session.scalar(
                select(Security.id).where(Security.symbol == symbol, Security.cik == cik)
            )
            if security_id is None:
                cache[symbol, cik] = (True, None)
            elif symbol not in tried:
                cache[symbol, cik] = (False, None)
            else:
                cache[symbol, cik] = (True, load_bars(session, run_id, security_id, last=outputsize))
        return cache[symbol, cik]

    return find


# ---------------------------------------------------------------------------
# 毎日の処理の入口と、push の前の確かめ
# ---------------------------------------------------------------------------


def read_due_symbols(path: Path, day: date) -> tuple[tuple[str, int], ...]:
    """`prices` が足して取る銘柄。控えが無い・読めないときは空（株価の取得は止めない）。"""
    try:
        return due_symbols(parse_followup(path.read_bytes())[1], day)
    except FileNotFoundError:
        return ()
    except (OSError, ValueError) as exc:  # OverlayError を含む
        print(f"警告: {_WHAT}を読めないので、足して取る銘柄はありません: {exc}", file=sys.stderr)
        return ()


def _previous(previous_dir: Path | None, name: str) -> bytes | None:
    path = None if previous_dir is None else previous_dir / name
    return path.read_bytes() if path is not None and path.exists() else None


def write_followup(
    session: Session, candidates: CandidateSet, *, previous_dir: Path | None, out_dir: Path
) -> None:
    """控えを足し、結果と集計を出して `out_dir` に書く。

    何かに失敗したら、前の 2 つのファイルをそのまま写して警告だけを出す（候補の一式の流れは止めない）。
    """
    old, old_summary = _previous(previous_dir, FOLLOWUP_NAME), _previous(previous_dir, SUMMARY_NAME)
    try:
        body, summary = _build(session, candidates, old)
    except Exception as exc:  # 控えを守るため、想定外の失敗でも前の分を引き継ぐ
        logger.warning("答え合わせの計算に失敗しました", exc_info=True)
        print(f"警告: {_WHAT}を前のまま引き継ぎます: {type(exc).__name__}: {exc}", file=sys.stderr)
        for name, data in ((FOLLOWUP_NAME, old), (SUMMARY_NAME, old_summary)):
            if data is not None:
                (out_dir / name).write_bytes(data)
        return
    (out_dir / FOLLOWUP_NAME).write_bytes(body)
    (out_dir / SUMMARY_NAME).write_bytes(summary)


def _build(session: Session, candidates: CandidateSet, old: bytes | None) -> tuple[bytes, bytes]:
    from sqlalchemy import select

    from src.market.signal_inputs import BENCHMARK_SYMBOL, load_bars
    from src.storage.models import PriceFetchRun, Security

    day = candidates.trade_date
    entries = () if old is None else parse_followup(old)[1]
    run = session.scalars(select(PriceFetchRun).order_by(PriceFetchRun.id.desc()).limit(1)).one()
    spy_id = session.scalars(select(Security.id).where(Security.symbol == BENCHMARK_SYMBOL)).one()
    kept = [entry for entry in entries if not _is_expired(entry, day)]
    settled = settle(
        kept,
        day=day,
        index=load_bars(session, run.id, spy_id),
        bars_of=_run_bars(session, run.id, run.outputsize),
    )
    current = add_entries(settled, candidates)
    summary = summarize(current, rules_version=CANDIDATES_VERSION, trade_date=day)
    waiting = len(due_symbols(current, day))
    print(
        f"答え合わせの控え {len(current)} 件（今日足した {len(current) - len(settled)} 件）・"
        f"結果の日が来て待っている {waiting} 銘柄"
    )
    return followup_bytes(day, current), summary_bytes(summary)


def verify_followup(previous_dir: Path | None, out_dir: Path) -> None:
    """push の前の確かめ（設計 6-1）。前の控えの行が残り、控え終えた結果が変わっていないこと。

    外れたら `OverlayError`。前のファイルをそのまま引き継いだときは、中身が壊れていても通す。
    """
    old, new = _previous(previous_dir, FOLLOWUP_NAME), _previous(out_dir, FOLLOWUP_NAME)
    old_summary, new_summary = _previous(previous_dir, SUMMARY_NAME), _previous(out_dir, SUMMARY_NAME)
    if (old, old_summary) == (new, new_summary):
        return
    if new is None or new_summary is None:
        raise OverlayError("前の控えか集計が、出力に無い")
    day, entries = parse_followup(new)
    expected = summarize(entries, rules_version=parse_summary(new_summary).rules_version, trade_date=day)
    if parse_summary(new_summary) != expected:
        raise OverlayError("集計が、控えから出る値と違う")
    if old is None:
        return
    found = {entry.key: entry for entry in entries}
    for before in parse_followup(old)[1]:
        if _is_expired(before, day):
            continue
        after = found.get(before.key)
        if after is None:
            raise OverlayError("前の控えの行が減っている")
        same = replace(
            after,
            moves={key: after.moves.get(key) for key in before.moves},  # type: ignore[misc]
            sales={key: after.sales.get(key) for key in before.sales},  # type: ignore[misc]
        )
        if same != before:
            raise OverlayError("控え終えた結果が変わっている")
