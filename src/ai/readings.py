"""論点ごとの読みの型と、3 社の見比べ（作り直し③ 設計 8 章。純粋関数）。

3 社の答えを 1 つにまとめない。多数決も代表の値も作らず、論点ごとに向きが分かれたかだけを決める。
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

from src.ai.points import Point
from src.ai.services import AI_SERVICES


class Direction(StrEnum):
    """材料の向き（銘柄の評価ではない）。"""

    GOOD = "good"
    BAD = "bad"
    NEITHER = "neither"
    UNKNOWN = "unknown"
    # 2 銘柄の材料の比べ（`compare` の本文だけが使う）
    A_STRONGER = "a"
    B_STRONGER = "b"
    CLOSE = "close"


DIRECTION_LABEL: Mapping[Direction, str] = {
    Direction.GOOD: "良い",
    Direction.BAD: "悪い",
    Direction.NEITHER: "どちらとも言えない",
    Direction.UNKNOWN: "分からない",
    Direction.A_STRONGER: "A が強い",
    Direction.B_STRONGER: "B が強い",
    Direction.CLOSE: "差は小さい",
}

# 本文の種類ごとの、答えてよい 4 語（並びは答え方の行に書く順）
ASPECT_WORDS = (Direction.GOOD, Direction.BAD, Direction.NEITHER, Direction.UNKNOWN)
COMPARE_WORDS = (Direction.A_STRONGER, Direction.B_STRONGER, Direction.CLOSE, Direction.UNKNOWN)
# 両方の社があれば「割れた」とみなす、反対向きの組
_OPPOSITES = (
    frozenset({Direction.GOOD, Direction.BAD}),
    frozenset({Direction.A_STRONGER, Direction.B_STRONGER}),
)


@dataclass(frozen=True)
class PointReading:
    """1 社の、1 つの論点の読み。`direction` が None なら読み取れなかった（「分からない」とは別）。"""

    direction: Direction | None
    refs: tuple[str, ...] = ()
    reason: str = ""


# 論点の鍵 → 読み
Readings = Mapping[str, PointReading]

UNREAD = PointReading(None)


def readings_to_json(readings: Readings) -> str:
    return json.dumps(
        {
            key: {
                "direction": None if reading.direction is None else reading.direction.value,
                "refs": list(reading.refs),
                "reason": reading.reason,
            }
            for key, reading in readings.items()
        },
        ensure_ascii=False,
    )


def readings_from_json(text: str | None) -> dict[str, PointReading]:
    """保存した読み。壊れていれば空（画面を止めない）。"""
    if not text:
        return {}
    try:
        return {
            str(key): PointReading(
                direction=None if item["direction"] is None else Direction(item["direction"]),
                refs=tuple(str(ref) for ref in item["refs"]),
                reason=str(item["reason"]),
            )
            for key, item in json.loads(text).items()
        }
    except (ValueError, TypeError, KeyError, AttributeError):
        return {}


# ---- 3 社の見比べ ----


class PointState(StrEnum):
    SPLIT = "split"  # 反対向きの両方（「良い」と「悪い」・「A が強い」と「B が強い」）がある
    DIFFERENT = "different"  # 語が 2 種類以上あるが、割れてはいない
    SAME = "same"
    SINGLE = "single"  # 向きを答えた社が 1 社
    UNREADABLE = "unreadable"  # 向きを答えた社が無い


POINT_STATE_TEXT: Mapping[PointState, str] = {
    PointState.SPLIT: "! 読みが割れた",
    PointState.DIFFERENT: "? 読みに差がある",
    PointState.SAME: "－ 読みがそろった",
    PointState.SINGLE: "? 1 社だけ",
    PointState.UNREADABLE: "? 読み取れなかった",
}

_COMPARABLE = frozenset({PointState.SPLIT, PointState.DIFFERENT, PointState.SAME})


@dataclass(frozen=True)
class ComparedPoint:
    """`readings` は貼った社だけを `AI_SERVICES` の順に（社の鍵, 読み）。"""

    point: Point
    state: PointState
    readings: tuple[tuple[str, PointReading], ...]


def _state(directions: Sequence[Direction]) -> PointState:
    kinds = set(directions)
    if not directions:
        return PointState.UNREADABLE
    if len(directions) == 1:
        return PointState.SINGLE
    if any(pair <= kinds for pair in _OPPOSITES):
        return PointState.SPLIT
    return PointState.SAME if len(kinds) == 1 else PointState.DIFFERENT


def compare_points(
    points: Sequence[Point], by_service: Mapping[str, Readings]
) -> tuple[ComparedPoint, ...]:
    """論点ごとに、貼られた社の向きを比べる。読み取れなかった社は数えない。"""
    compared = []
    for point in points:
        readings = tuple(
            (service.key, by_service[service.key].get(point.key, UNREAD))
            for service in AI_SERVICES
            if service.key in by_service
        )
        directions = [r.direction for _, r in readings if r.direction is not None]
        compared.append(ComparedPoint(point, _state(directions), readings))
    return tuple(compared)


def headline(compared: Sequence[ComparedPoint], service_labels: Sequence[str]) -> str:
    """先頭の 1 行。`service_labels` は貼った社の表示名（1 社以上）。"""
    if len(service_labels) == 1:
        return f"? 回答は 1 社だけです（{service_labels[0]}）"
    count = len(service_labels)
    split = [c.point.label for c in compared if c.state is PointState.SPLIT]
    if split:
        # 社の数は書かない。論点によって、読み取れた社の数が違う
        return f"! 読みが割れた論点: {len(split)}／{len(compared)}（{'・'.join(split)}）"
    comparable = [c for c in compared if c.state in _COMPARABLE]
    if not comparable:
        return "? 比べられる論点がありません（1 社だけ・読み取れなかった）"
    different = sum(c.state is PointState.DIFFERENT for c in comparable)
    tail = f"。読みに差がある論点 {different}" if different else ""
    return (
        f"－ 割れた論点はありません（比べられた論点 {len(comparable)}／{len(compared)}"
        f"・{count} 社{tail}）"
    )


# ---- 前回からの変化 ----


class ChangeKind(StrEnum):
    FIRST = "first"
    NOT_COMPARABLE = "not_comparable"
    SAME = "same"
    CHANGED = "changed"


def reading_changes(
    previous: Mapping[str, Readings] | None,
    current: Mapping[str, Readings],
    points: Sequence[Point],
) -> tuple[ChangeKind, tuple[str, ...]]:
    """前回と今回の向きを、社と論点の組ごとに比べる。鍵は社の鍵。良し悪しの矢印は付けない。

    「分からない」と「読み取れなかった」は、どちらかの回にあれば比べない。
    """
    if previous is None:
        return ChangeKind.FIRST, ("－ 初回",)
    skipped = (None, Direction.UNKNOWN)
    compared = 0
    lines = []
    for point in points:
        moves = []
        for service in AI_SERVICES:
            before = previous.get(service.key, {}).get(point.key, UNREAD).direction
            after = current.get(service.key, {}).get(point.key, UNREAD).direction
            if before is None or after is None or before in skipped or after in skipped:
                continue
            compared += 1
            if before is not after:
                moves.append(f"{service.label} {DIRECTION_LABEL[before]}→{DIRECTION_LABEL[after]}")
        if moves:
            lines.append(f"! 読みが変わった論点: {point.label}（{'、'.join(moves)}）")
    if not compared:
        return ChangeKind.NOT_COMPARABLE, ("? 比べられません",)
    if not lines:
        return ChangeKind.SAME, ("－ 前回と同じ",)
    return ChangeKind.CHANGED, tuple(lines)
