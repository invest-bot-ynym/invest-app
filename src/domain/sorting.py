"""並べ替え。仕様 4-1-1・4-2。

「どの順に並ぶか」は表示の都合ではなく規則を持つ計算なので、ドメインに置く。

規則は3つだけ。
1. 欠損は常に末尾（昇順でも降順でも）
2. 同値はティッカーの昇順（読み込むたびに並びが入れ替わらないようにする）
3. 上限使用率はサテライトにしか無い（コアは値が出ないので末尾）

向きは軸ごとに固定し、昇降の切り替えを作らない。どの軸にも役に立つ向きが
1つしかなく、切り替えを付けるとURLの状態とテストの組み合わせが倍になるだけ。

比べるのは丸める前の値。表示が同じ文字列でも順序は決まる。
"""

from collections.abc import Callable, Sequence
from decimal import Decimal
from enum import StrEnum

from src.domain.candidate import buy_price_gap
from src.domain.satellite import satellite_usage
from src.domain.screen_state import satellite_cost_basis
from src.domain.types import Candidate, Holding, Settings
from src.domain.valuation import value_holding


class HoldingSort(StrEnum):
    """保有節の並べ替えの軸。値がそのまま URL のクエリに入る。"""

    VALUE = "value"
    GAIN_RATIO = "gain_ratio"
    YIELD = "yield"
    USAGE = "usage"


class CandidateSort(StrEnum):
    """候補節の並べ替えの軸。"""

    GAP = "gap"
    YIELD = "yield"


HOLDING_SORT_DEFAULT = HoldingSort.VALUE
CANDIDATE_SORT_DEFAULT = CandidateSort.GAP

HOLDING_SORT_LABEL: dict[HoldingSort, str] = {
    HoldingSort.VALUE: "評価額",
    HoldingSort.GAIN_RATIO: "損益率",
    HoldingSort.YIELD: "利回り",
    HoldingSort.USAGE: "上限",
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


def _holding_value(
    holding: Holding, key: HoldingSort, settings: Settings
) -> Decimal | None:
    valuation = value_holding(holding)
    if key is HoldingSort.VALUE:
        return valuation.market_value
    if key is HoldingSort.GAIN_RATIO:
        return valuation.gain_ratio
    if key is HoldingSort.YIELD:
        return holding.dividend_yield
    # USAGE。コア銘柄は strategy が None なので値が出ず、末尾へ行く
    if holding.strategy is None:
        return None
    limit = settings.limit_for(holding.strategy)
    return satellite_usage(satellite_cost_basis(holding), limit).ratio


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


def sort_holdings(
    holdings: Sequence[Holding], key: HoldingSort, settings: Settings
) -> tuple[Holding, ...]:
    """保有節の並べ替え。上限は銘柄の戦略ごとに引く（設計書 4-5）。

    使用率は % なので、上限が違う銘柄同士でも比較できる。
    """
    return _ordered(
        holdings,
        lambda h: _holding_value(h, key, settings),
        lambda h: h.ticker,
        ascending=False,  # 保有側に昇順の軸は無い（どれも「大きいほうが上」）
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
