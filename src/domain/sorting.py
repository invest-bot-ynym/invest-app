"""並べ替え。仕様 4-1-1・4-2。

「どの順に並ぶか」は表示の都合ではなく規則を持つ計算なので、ドメインに置く。

規則は2つだけ。
1. 欠損は常に末尾（昇順でも降順でも）
2. 同値はティッカーの昇順（読み込むたびに並びが入れ替わらないようにする）

保有の軸は「既定の並び（枠の順〔長期保有・乗換・育成〕、枠の中はティッカー順）」と「買値からの %」の2つ。金額・上限・
配当利回りの軸は外した（分析特化への作り直し）。

向きは軸ごとに固定し、昇降の切り替えを作らない。どの軸にも役に立つ向きが
1つしかなく、切り替えを付けるとURLの状態とテストの組み合わせが倍になるだけ。

比べるのは丸める前の値。表示が同じ文字列でも順序は決まる。
"""

from collections.abc import Callable, Sequence
from decimal import Decimal
from enum import StrEnum

from src.domain.candidate import buy_price_gap
from src.domain.entry import holding_pct_from_entry
from src.domain.labels import SEGMENT_LABEL
from src.domain.types import Candidate, Holding

# 枠の並び。表示名の表の順（長期保有 → 乗換戦略 → 育成戦略）を正とする
_SEGMENT_ORDER = tuple(SEGMENT_LABEL)

class HoldingSort(StrEnum):
    """保有節の並べ替えの軸。値がそのまま URL のクエリに入る。"""

    DEFAULT = "default"
    GAIN_RATIO = "gain_ratio"  # 買値からの %


class CandidateSort(StrEnum):
    """候補節の並べ替えの軸。"""

    GAP = "gap"
    YIELD = "yield"


HOLDING_SORT_DEFAULT = HoldingSort.DEFAULT
CANDIDATE_SORT_DEFAULT = CandidateSort.GAP

HOLDING_SORT_LABEL: dict[HoldingSort, str] = {
    HoldingSort.DEFAULT: "既定の並び",
    HoldingSort.GAIN_RATIO: "買値からの %",
}

CANDIDATE_SORT_LABEL: dict[CandidateSort, str] = {
    CandidateSort.GAP: "想定買値",
    CandidateSort.YIELD: "利回り",
}


def parse_holding_sort(value: str | None) -> HoldingSort:
    """不正な値・未知の値は既定へ戻す。404 にしない（仕様 4-3）。"""
    # 未指定も既定。Enum へ None を渡した ValueError に頼らず、先に分ける
    if value is None:
        return HOLDING_SORT_DEFAULT
    try:
        return HoldingSort(value)
    except ValueError:
        return HOLDING_SORT_DEFAULT


def parse_candidate_sort(value: str | None) -> CandidateSort:
    if value is None:
        return CANDIDATE_SORT_DEFAULT
    try:
        return CandidateSort(value)
    except ValueError:
        return CANDIDATE_SORT_DEFAULT


def _holding_value(holding: Holding, key: HoldingSort) -> Decimal | None:
    if key is HoldingSort.GAIN_RATIO:
        return holding_pct_from_entry(holding)
    # DEFAULT は枠の順。保有側は大きいほうが上なので、先の枠ほど大きい値にする
    return Decimal(-_SEGMENT_ORDER.index(holding.segment))


def _candidate_value(candidate: Candidate, key: CandidateSort) -> Decimal | None:
    if key is CandidateSort.YIELD:
        return candidate.dividend_yield
    # GAP。金額差ではなく率で比べる。株価の水準が違う銘柄を並べるため
    return buy_price_gap(candidate.price, candidate.target_buy_price).ratio


def _ordered[T](
    items: Sequence[T],
    value_of: Callable[[T], Decimal | None],
    ticker_of: Callable[[T], str],
    *,
    ascending: bool,
) -> tuple[T, ...]:
    """3規則をここだけで実現する。軸ごとに書き分けない。"""

    def sort_key(item: T) -> tuple[bool, Decimal, str]:
        value = value_of(item)
        # 規則1。False < True なので、欠損は必ず末尾へ行く
        missing = value is None
        # 降順は値を反転して昇順ソートに揃える。欠損は値を持たないので 0 で埋める
        # （missing が先に効くので、この 0 が順序に影響することはない）
        if value is None:
            ordering = Decimal("0")
        else:
            ordering = value if ascending else -value
        # 規則2
        return (missing, ordering, ticker_of(item))

    return tuple(sorted(items, key=sort_key))


def sort_holdings(holdings: Sequence[Holding], key: HoldingSort) -> tuple[Holding, ...]:
    """保有節の並べ替え。既定は枠の順（同じ枠はティッカー順）、買値からの % は大きいほうが上。"""
    return _ordered(
        holdings,
        lambda h: _holding_value(h, key),
        lambda h: h.ticker,
        ascending=False,  # 保有側に昇順の軸は無い（「大きいほうが上」）
    )


def sort_candidates(
    candidates: Sequence[Candidate], key: CandidateSort
) -> tuple[Candidate, ...]:
    """候補節の並べ替え。"""
    return _ordered(
        candidates,
        lambda c: _candidate_value(c, key),
        lambda c: c.ticker,
        # gap だけ昇順。買値に近いものが上に来て、到達済みが先頭になる
        ascending=key is CandidateSort.GAP,
    )
