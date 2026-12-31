"""株価を取る銘柄の選び方（作り直し② C 部。設計 10-2・計画の判断 3）。

rotation と multibagger の、株価の要らない条件がそろった会社だけを取る。数の上限は枠ごとの定数で、
時間かクレジットが足りなければここを下げる。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction

BENCHMARK_SYMBOL = "SPY"

ROTATION_CAP = 500
# 条件がそろった会社を全部取れる数（2026-12-29 の公開データで多くても 188 社）。50 のときは、株式数の減りが小さい
# 会社が、判定の前に落ちていた。枠を超えるときは `price_fetch._trim_to_budget` が乗換の後ろから減らす
MULTIBAGGER_CAP = 200
# 値段の高さ（設計 30 章）だけのために取る core の会社の数。1 日の枠 720 から予備 20 と使用量の確認を引いた約 699 に、
# ほかの約 675 系列と一緒に収まる数（20 社だと 709 になり、乗換の候補が削られる。2026-12-31 に実数で確かめた）
CORE_CAP = 10
# 乗換の材料は「分割だけ調整」だけで出る。育成は時価総額に、調整なしの終値と分割の比率も要る（判断 4）
ROTATION_MODES = ("splits",)
MULTIBAGGER_MODES = ("splits", "none")
CORE_MODES = ("splits", "none")  # 1 株利益を、提出された日の株数の基準で割るため
BENCHMARK_MODES = ("splits",)


@dataclass(frozen=True)
class PriceCandidate:
    """株価の要らない条件がそろった 1 銘柄。`order_value` は取る順に使う値。"""

    symbol: str
    security_id: int
    order_value: Fraction


@dataclass(frozen=True)
class SelectionItem:
    symbol: str
    security_id: int | None
    basis: str
    rank: int
    status: str
    reason: str
    modes: tuple[str, ...]  # 取る調整方式。取得と予算の両方がこれを使う


def select_price_targets(
    rotation: Sequence[PriceCandidate],
    multibagger: Sequence[PriceCandidate],
    *,
    benchmark_security_id: int,
    sectors: Sequence[tuple[str, int]] = (),
    core: Sequence[PriceCandidate] = (),
    rotation_cap: int = ROTATION_CAP,
    multibagger_cap: int = MULTIBAGGER_CAP,
) -> tuple[SelectionItem, ...]:
    """SPY → 業種の ETF → 育成（株式数の増加の少ない順）→ core（渡した順）→ 乗換（売上の伸びの高い順）→ 上限に入らなかった銘柄。

    同じ値は ticker の順。2 つ以上の枠に入る銘柄は 1 行にまとめ、取る種類は全部を合わせたもの。
    育成と core を先に置くのは、途中でクレジットが尽きても 2 種類がそろうようにするため。
    `core` は値段の高さを出す会社だけ（取る数に切ってから渡す）。候補の判定には使わない（`candidate_run`）。
    `sectors` は（ticker, security_id）。SPY と同じ `benchmark` にする（枠が足りない日も間引かれない。
    新しい種類の名前を足すと、株価 DB の制約が変わって版が上がる）。
    """
    growth = sorted(rotation, key=lambda c: (-c.order_value, c.symbol, c.security_id))
    dilution = sorted(multibagger, key=lambda c: (c.order_value, c.symbol, c.security_id))
    chosen = [
        *((c, MULTIBAGGER_MODES) for c in dilution[:multibagger_cap]),
        *((c, CORE_MODES) for c in core),
        *((c, ROTATION_MODES) for c in growth[:rotation_cap]),
    ]
    modes: dict[str, tuple[str, ...]] = {}
    ordered: dict[str, PriceCandidate] = {}
    for candidate, wanted in chosen:
        ordered.setdefault(candidate.symbol, candidate)
        have = modes.get(candidate.symbol, ())
        modes[candidate.symbol] = have + tuple(m for m in wanted if m not in have)
    left_out: dict[str, PriceCandidate] = {}
    for candidate in (*dilution[multibagger_cap:], *growth[rotation_cap:]):
        if candidate.symbol not in ordered:
            left_out.setdefault(candidate.symbol, candidate)

    items = [
        SelectionItem(
            symbol=symbol,
            security_id=security_id,
            basis="benchmark",
            rank=rank,
            status="selected",
            reason="",
            modes=BENCHMARK_MODES,
        )
        for rank, (symbol, security_id) in enumerate(
            ((BENCHMARK_SYMBOL, benchmark_security_id), *sectors), start=1
        )
    ]
    for status, group in (("selected", ordered), ("excluded_by_cap", left_out)):
        for symbol, candidate in group.items():
            if symbol == BENCHMARK_SYMBOL:
                continue
            items.append(
                SelectionItem(
                    symbol=symbol,
                    security_id=candidate.security_id,
                    basis="candidate",
                    rank=len(items) + 1,
                    status=status,
                    reason="",
                    modes=modes.get(symbol, ()),
                )
            )
    return tuple(items)
