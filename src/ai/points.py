"""3 社に同じ順で聞く「論点」の一覧（作り直し③ 設計 6 章。純粋関数）。

論点は Python が立てる。AI に選ばせると、社ごとに違う材料を挙げて比べられない。
保存と前回との比べは、本文の中の番号（P1…）ではなく鍵で行う。
問いの文・結ぶ事実・論点の数を変えたら `POINTS_VERSION` を上げる。
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from enum import StrEnum
from typing import Any

from src.analysis.segments import Segment

POINTS_VERSION = 6


class Condition(StrEnum):
    """いつもは立てない論点の、立てる条件。"""

    DIVIDEND_CUT = "dividend_cut"  # 減配の合図が出ている
    PRICE_DROP = "price_drop"  # 直近 252 取引日の高値から 20% 以上下げている
    EARNINGS = "earnings"  # 今の決算期について、まだ聞いていない
    MEMO = "memo"  # 本文に入れる資料メモがある
    VALUATION = "valuation"  # 値段の高さの値がある（毎日調べる会社だけ）


@dataclass(frozen=True)
class PointSpec:
    """論点 1 つの決まり。`good` は「良い」が指すこと、`facts` は結ぶ事実の鍵。"""

    key: str
    label: str
    question: str
    good: str
    facts: tuple[str, ...]
    segments: tuple[Segment, ...]
    when: Condition | None = None
    # 仮説があるときの問いと「良い」（無ければ同じ文のまま）
    thesis_question: str | None = None
    thesis_good: str | None = None
    # 2 銘柄（A と B）を比べるときの問いと、「強い」が指すこと（無ければ比べでは立てない）
    compare_question: str | None = None
    compare_good: str | None = None


@dataclass(frozen=True)
class NumberedFact:
    """本文の中で番号を振った事実（F01…）と資料メモ（M01…）。"""

    no: str
    key: str
    name: str
    value: str
    as_of: str | None


@dataclass(frozen=True)
class Point:
    """本文に立てた論点。`facts` は本文の中の事実の番号（F01…）。"""

    no: str
    key: str
    label: str
    question: str
    good: str
    facts: tuple[str, ...]


_CORE = (Segment.CORE,)
_ROTATION = (Segment.ROTATION,)
_MULTIBAGGER = (Segment.MULTIBAGGER,)
_ALL = tuple(Segment)

_MEMO_FACTS = ("memo_1", "memo_2")
# 資料メモの説明と突き合わせる、枠ごとの主な数字
_GROWTH_NUMBERS = ("revenue_growth", "gross_profit_growth", "gross_margin", "share_change")
_MEMO_NUMBERS = {
    Segment.CORE: ("payout_ratio", "fcf_coverage", "dividend_change"),
    Segment.ROTATION: _GROWTH_NUMBERS,
    Segment.MULTIBAGGER: _GROWTH_NUMBERS,
}

POINTS: tuple[PointSpec, ...] = (
    PointSpec(
        "dividend_cover",
        "配当の余力",
        "配当は、利益と現金で賄えているか",
        "賄えている",
        ("payout_ratio", "fcf_coverage", "is_loss", "condition:covered", "fy_fcf"),
        _CORE,
    ),
    PointSpec(
        "dividend_trend",
        "配当の伸び",
        "配当は続いて増えているか",
        "増えている",
        (
            "dividend_streak",
            "dividend_change",
            "dps_ttm",
            "condition:streak",
            "signal:core_dividend_cut",
        ),
        _CORE,
    ),
    PointSpec(
        "balance",
        "負債と現金の向き",
        "負債と営業キャッシュフローの向きは、配当を続ける妨げになっていないか",
        "妨げになっていない",
        ("debt", "operating_cf", "fy_debt_to_equity", "fy_interest_cover"),
        _CORE,
    ),
    PointSpec(
        "earning_power",
        "稼ぐ力",
        "自分の資本で稼ぐ力（ROE）は、現金を伴って年度ごとに続いているか",
        "続いている",
        ("fy_roe", "fy_cash_backing", "fy_cash_margin", "fy_debt_to_equity", "fy_inventory_turnover"),
        _CORE,
    ),
    PointSpec(
        "valuation",
        "値段の高さ",
        "PER は、この会社の過去 3 年と比べて高い側に寄っていないか",
        "高い側に寄っていない",
        ("valuation", "fy_eps"),
        _CORE,
        Condition.VALUATION,
    ),
    PointSpec(
        "dividend_cut",
        "減配の理由",
        "会社が説明する減配の理由は、配当が元に戻る見込みを示しているか",
        "示している",
        ("signal:core_dividend_cut", "dividend_change", "filings", *_MEMO_FACTS),
        _CORE,
        Condition.DIVIDEND_CUT,
    ),
    PointSpec(
        "momentum",
        "株価の強さ",
        "株価の強さは続いているか",
        "続いている",
        ("distance_from_high", "excess_return", "month_return", "condition:strength"),
        _ROTATION,
        compare_question="株価は、A と B のどちらが指数より強いか",
        compare_good="指数に対する上昇率が高く、「強さ」の条件がそろっている",
    ),
    PointSpec(
        "overheat",
        "上がりすぎ",
        "上がりすぎの状態を免れているか",
        "免れている",
        (
            "above_average",
            "month_return",
            "week_return",
            "month_peak",
            "week_peak",
            "rise_from_low",
            "condition:not_overextended",
        ),
        _ROTATION,
        compare_question="上がりすぎの状態から遠いのは、A と B のどちらか",
        compare_good="「上がりすぎていない」の条件がそろっている",
    ),
    PointSpec(
        "growth",
        "売上と粗利益の伸び",
        "売上と粗利益は伸びているか",
        "伸びている",
        (
            "revenue_growth",
            "gross_profit_growth",
            "gross_profit_to_assets",
            "condition:growth",
            "condition:quality",
            "fy_revenue",
            "fy_margin",
        ),
        _ROTATION,
        compare_question="売上と粗利益の伸びは、A と B のどちらが大きいか",
        compare_good="伸びが大きい",
    ),
    PointSpec(
        "revenue",
        "売上の伸び",
        "売上は伸びているか",
        "伸びている",
        (
            "revenue_growth",
            "condition:revenue",
            "fy_revenue",
            "thesis_revenue_growth",
            "thesis_revenue_move",
            "signal:multibagger_thesis_broken",
            "signal:multibagger_thesis_stalled",
        ),
        _MULTIBAGGER,
        thesis_question="売上の伸びは、仮説が見込んだ形で続いているか",
        thesis_good="続いている",
    ),
    PointSpec(
        "margin",
        "粗利益率",
        "粗利益率は保たれているか",
        "保たれている",
        ("gross_margin", "margin_move", "fy_margin", "thesis_margin", "thesis_margin_move"),
        _MULTIBAGGER,
    ),
    PointSpec(
        "quality",
        "育ち方",
        "育ち方（資産の伸びと利益の伸びの釣り合い）は保たれているか",
        "保たれている",
        ("asset_profit_gap", "condition:gap", "signal:multibagger_growth_worse", "fy_inventory_turnover"),
        _MULTIBAGGER,
    ),
    PointSpec(
        "cash",
        "現金を生む力",
        "現金を生む力（FCF）は、年度ごとに育っているか",
        "育っている",
        ("fy_fcf", "condition:fcf", "fcf_yield", "fy_cash_backing", "fy_cash_margin"),
        _MULTIBAGGER,
    ),
    PointSpec(
        "leverage",
        "負債の重さ",
        "株主資本に対する負債と、営業利益に対する利息は、年度ごとに重くなっていないか",
        "重くなっていない",
        ("fy_debt_to_equity", "fy_interest_cover"),
        _MULTIBAGGER,
    ),
    PointSpec(
        "dilution",
        "株式数の増え方",
        "株式数は、1 株あたりの取り分を薄めるほど増えていないか",
        "増えていない",
        ("share_change", "condition:shares", "condition:quality", "fy_eps"),
        (Segment.ROTATION, Segment.MULTIBAGGER),
        compare_question="1 株あたりの取り分を薄めていないのは、A と B のどちらか",
        compare_good="株式数が増えていない",
    ),
    PointSpec(
        "price_drop",
        "株価の下げ",
        "株価の下げは、市場全体の下げの範囲に収まっているか",
        "収まっている",
        ("price_drop", "spy_change", "filings"),
        _ALL,
        Condition.PRICE_DROP,
    ),
    PointSpec(
        "earnings",
        "新しい決算",
        "新しい決算の数字は、前の年の同じ期より良くなっているか",
        "良くなっている",
        ("quarter_revenue", "quarter_operating_income", "quarter_net_income", "fy_eps"),
        _ALL,
        Condition.EARNINGS,
    ),
    PointSpec(
        "memo",
        "資料の説明",
        "資料メモに書かれた会社の説明は、数字と合っているか",
        "合っている",
        _MEMO_FACTS,
        _ALL,
        Condition.MEMO,
        compare_question="資料メモに書かれた会社の説明が、数字で裏付けられているのは、A と B のどちらか",
        compare_good="説明と数字が合っている",
    ),
)


def specs_for(segment: Segment, conditions: frozenset[Condition]) -> tuple[PointSpec, ...]:
    """その枠で、条件に当たって立つ論点（表の順）。資料メモの論点には、枠の主な数字も結ぶ。"""
    return tuple(
        replace(spec, facts=(*spec.facts, *_MEMO_NUMBERS[segment]))
        if spec.when is Condition.MEMO
        else spec
        for spec in POINTS
        if segment in spec.segments and (spec.when is None or spec.when in conditions)
    )


def number_points(
    specs: Sequence[PointSpec], fact_numbers: Mapping[str, str], *, thesis: bool = False
) -> tuple[Point, ...]:
    """論点に P1 から番号を振り、結ぶ事実を本文の番号に直す（本文に無い事実は結ばない）。"""
    return tuple(
        Point(
            no=f"P{index}",
            key=spec.key,
            label=spec.label,
            question=(thesis and spec.thesis_question) or spec.question,
            good=(thesis and spec.thesis_good) or spec.good,
            facts=tuple(fact_numbers[key] for key in spec.facts if key in fact_numbers),
        )
        for index, spec in enumerate(specs, start=1)
    )


# ---- 今の銘柄（A）と候補（B）の比べ（rotation だけ） ----


def side_keys(key: str) -> tuple[str, str]:
    """事実の鍵 → 本文の中の A と B の鍵。"""
    return f"a:{key}", f"b:{key}"


def compare_specs(*, with_memos: bool) -> tuple[PointSpec, ...]:
    """比べで立てる論点（表の順）。資料メモの論点は、両方の銘柄にメモがあるときだけ。"""
    conditions = frozenset({Condition.MEMO}) if with_memos else frozenset[Condition]()
    return tuple(
        spec for spec in specs_for(Segment.ROTATION, conditions) if spec.compare_question is not None
    )


def number_compare_points(
    specs: Sequence[PointSpec], fact_numbers: Mapping[str, str]
) -> tuple[Point, ...]:
    """比べの論点に P1 から番号を振る。結ぶのは、A と B の両方にある事実だけ（片方だけでは比べられない）。"""
    points = []
    for index, spec in enumerate(specs, start=1):
        assert spec.compare_question is not None and spec.compare_good is not None
        pairs = (side_keys(key) for key in spec.facts)
        numbers = tuple(
            fact_numbers[key]
            for pair in pairs
            if all(key in fact_numbers for key in pair)
            for key in pair
        )
        points.append(
            Point(
                no=f"P{index}",
                key=spec.key,
                label=spec.label,
                question=spec.compare_question,
                good=spec.compare_good,
                facts=numbers,
            )
        )
    return tuple(points)


def points_to_json(points: Sequence[Point]) -> str:
    return json.dumps([asdict(point) for point in points], ensure_ascii=False)


def _point(item: Any) -> Point:
    texts = {name: item[name] for name in ("no", "key", "label", "question", "good")}
    facts = tuple(item["facts"])
    if not all(isinstance(text, str) for text in (*texts.values(), *facts)):
        raise TypeError("論点の欄が文字ではない")
    return Point(**texts, facts=facts)


def points_from_json(text: str | None) -> tuple[Point, ...]:
    """保存した論点。壊れていれば空（画面を止めない）。"""
    if not text:
        return ()
    try:
        return tuple(_point(item) for item in json.loads(text))
    except (ValueError, TypeError, KeyError):
        return ()
