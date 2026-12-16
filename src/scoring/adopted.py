"""指標1本の由来を平坦化する（B-2 追加分）。

`MetricOutcome` は指標の計算結果だが、実際に採用した報告値（`AdoptedFact`）は
`Provenance` の変種ごとに違う深さ・違う経路に埋もれている
（`TtmValue` は四半期×由来、`FcfTtm` は営業CFとCapExの両方、
`AverageEquityValue` は期首・期末それぞれの株主資本合計、というように形が違う）。
ここでその違いを吸収し、由来を一段に均して返す。

このパッケージ（src/scoring/）は純粋ロジックだけを置く。
HTTP・DB・ファイルを import しない。
"""

from datetime import date
from typing import assert_never

from src.scoring.average_equity import AverageEquityValue
from src.scoring.fcf import FcfTtm
from src.scoring.metric_value import MetricOutcome, Provenance
from src.scoring.normalize import FyValue
from src.scoring.provenance import AdoptedFact, BalanceValue, TtmValue
from src.scoring.values import Available


def _facts_from_provenance(provenance: Provenance) -> tuple[AdoptedFact, ...]:
    """由来1件から `AdoptedFact` を取り出す（`Provenance` の変種ごとに経路が違う）。"""
    if isinstance(provenance, TtmValue):
        return tuple(fact for quarter in provenance.quarters for fact in quarter.inputs)
    if isinstance(provenance, BalanceValue):
        return (provenance.fact,)
    if isinstance(provenance, FyValue):
        return (provenance.fact,)
    if isinstance(provenance, AverageEquityValue):
        # 期首・期末とも `BalanceValue`（株主資本合計）なので、上の `BalanceValue` の
        # 分岐と同じく fact を1件ずつ取る（2026-09-23 に普通株主資本から変更。計画 N3）
        return (provenance.opening.fact, provenance.closing.fact)
    if isinstance(provenance, FcfTtm):
        facts: list[AdoptedFact] = []
        for quarter in provenance.quarters:
            facts.extend(quarter.operating_cf.inputs)
            facts.extend(quarter.capex.raw.inputs)
        return tuple(facts)
    # ⚠ `Provenance` に新しい変種が足されたら、**mypy がここで止める**
    # （上の isinstance 連鎖で絞り切れていないと `Never` にならないため）。
    # ⚠ 実行時の `raise` にしない。それでは「その変種が実際に計算される経路を
    # テストが通ったとき」にしか鳴らず、気づくのが3本立てのゲートより後になる。
    # 黙って空を返すと、新しい経路の由来が欠けたまま先へ進んでしまう。
    assert_never(provenance)


def _sort_key(
    fact: AdoptedFact,
) -> tuple[str, str, str, date, tuple[int, int], tuple[int, date]]:
    """`AdoptedFact` の全順序キー。

    `qtrs` / `start` は `None` になりうるので、`None` を先頭へ寄せた
    2要素タプルへ包んでから比較する（`None` と `int` / `date` を直接
    比較すると `TypeError` になる）。
    """
    qtrs_key = (0, fact.qtrs) if fact.qtrs is not None else (1, -1)
    start_key = (0, fact.start) if fact.start is not None else (1, date.min)
    return (fact.tag, fact.unit, fact.accn, fact.end, qtrs_key, start_key)


def adopted_facts(outcome: MetricOutcome) -> tuple[AdoptedFact, ...]:
    """指標1本の計算に実際に採用した `AdoptedFact` を、重複を除いて返す。

    `Missing` / `NotAcquired` は由来を持たないので空タプルを返す。
    戻り値の順序は `_sort_key` で決定的にする（`set` の反復順に依存しない）。
    """
    if not isinstance(outcome, Available):
        return ()
    facts: set[AdoptedFact] = set()
    for metric_input in outcome.value.inputs:
        facts.update(_facts_from_provenance(metric_input.provenance))
    return tuple(sorted(facts, key=_sort_key))
