"""今の銘柄（A）と候補（B）の材料を比べる本文（作り直し③ 設計 12-2・C 部の計画の判断 9〜14。純粋関数）。

rotation だけ。題の行・決まり・答え方の章・照合の印は、1 銘柄の本文（`src/ai/prompt.py`）と同じ部品を使う。
同じ材料を A・B の順に隣どうしで並べる。片方にしか無い材料は比べられないので載せない。

⚠ どちらを持っているかは書かない（「A」「B」と銘柄の名前だけ）。
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date

from src.ai.memos import MemoText, number_memos
from src.ai.points import Point, compare_specs, number_compare_points, side_keys
from src.ai.prompt import (
    ANSWER_SECTION,
    FACTS_SECTION,
    PROMPT_LIMIT,
    BuiltPrompt,
    Fact,
    NumberedFact,
    PromptTooLongError,
    answer_rules,
    fact_line,
    head_lines,
    numbered,
    point_line,
    sealed,
    segment_line,
    shrink_steps,
)
from src.ai.readings import COMPARE_WORDS
from src.analysis.segments import Segment

# 2 銘柄ぶんを上限に収めるため、年度ごとの値は新しい 3 期まで（設計 5-1）
COMPARE_PERIODS = 3
_RULE = (
    "- 論点ごとに、A と B の材料のどちらが強いかだけを書く。"
    "どちらの銘柄が良いか、乗り換えるかどうかは書かない"
)
_DIRECTION_NOTE = "銘柄の名前ではなく A・B と書く。論点の「強い」の意味に照らした向きです"


@dataclass(frozen=True)
class CompareSide:
    """比べる 1 銘柄。`memo` は本文に入れる資料メモ（両方の銘柄にあるときだけ渡す）。"""

    ticker: str
    name: str
    facts: tuple[Fact, ...]
    memo: MemoText | None = None


@dataclass(frozen=True)
class CompareSource:
    """`basis_period_end` は A の会社の材料の決算期（本文の行に残すだけ）。"""

    basis_date: date
    a: CompareSide
    b: CompareSide
    notes: tuple[str, ...] = ()
    basis_period_end: date | None = None


@dataclass(frozen=True)
class SharedFact:
    """両方の銘柄にある材料 1 つ。"""

    a: Fact
    b: Fact


def shared_facts(source: CompareSource) -> tuple[SharedFact, ...]:
    """比べの論点に使う材料のうち、両方の銘柄にあるもの（A の並びの順）。"""
    used = {key for spec in compare_specs(with_memos=True) for key in spec.facts}
    other = {fact.key: fact for fact in source.b.facts}
    return tuple(
        SharedFact(fact, other[fact.key])
        for fact in source.a.facts
        if fact.key in used and fact.key in other
    )


def _side_name(name: str, side: int) -> str:
    """「A の売上の伸び」「A の 1 株あたりの利益」。数字や英字で始まる名前の前は空ける。"""
    return f"{'AB'[side]} の{' ' if name[0].isascii() else ''}{name}"


def _side_fact(fact: Fact, side: int) -> Fact:
    return replace(
        fact,
        key=side_keys(fact.key)[side],
        name=_side_name(fact.name, side),
        periods=fact.periods[:COMPARE_PERIODS],
    )


def _side_memos(source: CompareSource) -> tuple[NumberedFact, ...]:
    """M01 が A、M02 が B。論点に結べるよう、鍵は同じ種類のメモ（`memo_1`）の A と B にする。"""
    if source.a.memo is None or source.b.memo is None:
        return ()
    memos = number_memos((source.a.memo, source.b.memo))
    keys = side_keys(memos[0].key)
    return tuple(
        replace(memo, key=keys[side], name=_side_name(memo.name, side))
        for side, memo in enumerate(memos)
    )


def _text(
    source: CompareSource,
    facts: Sequence[NumberedFact],
    points: Sequence[Point],
    notes: Sequence[str],
    code: str,
) -> str:
    a, b = source.a, source.b
    subject = f"A（{a.ticker} {a.name}）と B（{b.ticker} {b.name}）の材料の比べ"
    parts = [
        *head_lines(subject, source.basis_date, code),
        "",
        "## 1. 枠と 2 つの銘柄",
        segment_line(Segment.ROTATION),
        _RULE,
        "",
        FACTS_SECTION,
        *(fact_line(fact) for fact in facts),
        *(f"- {note}" for note in notes),
        "",
        "## 3. 論点",
        *(point_line(point, "強い") for point in points),
        "",
        ANSWER_SECTION,
        answer_rules(COMPARE_WORDS, _DIRECTION_NOTE, code),
    ]
    return "\n".join(parts) + "\n"


def build_compare_prompt(source: CompareSource, *, limit: int = PROMPT_LIMIT) -> BuiltPrompt:
    """比べの本文を組む。上限を超えるときは、古い期 → 資料メモ（A と B の両方）の順に落とす。"""
    pairs = [
        _side_fact(fact, side)
        for shared in shared_facts(source)
        for side, fact in enumerate((shared.a, shared.b))
    ]
    all_memos = _side_memos(source)
    longest = max((len(fact.periods) for fact in pairs), default=0)
    # 資料メモは A と B の組で 1 つと数える（片方だけ残しても比べられない）
    for periods, count, extra in shrink_steps(longest, 1 if all_memos else 0):
        memos = all_memos if count else ()
        specs = compare_specs(with_memos=bool(memos))
        keys = {key for spec in specs for name in spec.facts for key in side_keys(name)}
        facts = (*numbered(pairs, keys, periods), *memos)
        points = number_compare_points(specs, {fact.key: fact.no for fact in facts})
        notes = (*source.notes, *extra)
        text, code = sealed(lambda code: _text(source, facts, points, notes, code))
        if len(text) <= limit:
            return BuiltPrompt(text=text, match_code=code, facts=facts, points=points)
    raise PromptTooLongError(f"本文が {limit} 字に収まりません")
