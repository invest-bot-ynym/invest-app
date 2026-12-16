"""残高（instant balance）の選択（設計 4-1-4-1章「残高の取得経路」・6-3-2章）。

LongTermDebtNoncurrent / Assets（Red Flag の入力）専用。

1. TTM.end と同日（許容差0日）の fact を Point-in-time 選択する
2. 同日候補があるのに一意化できなければ `判定不能`
3. 同日値が無ければ `判定不能`
   （タグの不在を「残高ゼロ」と読まない）

⚠ どの経路を通ったかの記録は持たない（設計 12-5節の裁定）。
方式B では取得経路が1つになるので、区別そのものが無くなる。採用した1件の
由来は `BalanceValue.fact` が持つ。
⚠ companyconcept へのフォールバックは撤去した（設計の完了条件14。
B-1 の工程 T17）。取得経路は `financial_facts`（FSDS 由来）の候補の1本だけ
（引数名の `frames_candidates` は方式A の名残で、中身は FSDS 由来の候補）。
⚠ Current Ratio 系の残高（AssetsCurrent 等）にはこの関数を使わない。
"""

from collections.abc import Sequence
from datetime import date, datetime

from src.scoring.point_in_time import (
    CandidateFact,
    SelectionStatus,
    select_fact,
)
from src.scoring.provenance import AdoptedFact, BalanceValue
from src.scoring.values import Available, Missing, MissingKind


def _is_instant(fact: CandidateFact) -> bool:
    """その候補が時点値（残高）か（設計 6-0節）。

    期間の正本は `qtrs` だけ（B-2 で `CandidateFact.qtrs` は必須になったので、
    `start` との二本立ては畳んだ。`metrics.py` の同名の関数と同じ流儀。
    ⚠ **import はしない**——`balances.py` が `metrics.py` に依存する向きを作らない）。
    ⚠ **`start is None` で見てはならない**。方式B（FSDS）の行は `start` が常に
    `None` なので、期間行（`qtrs>=1`）まで残高の候補に入る（2026-09-21 の
    統合テスト T15 で実測。`qtrs=4` の行が残高として採用され、同じ `end` に
    `qtrs=0` と `qtrs=4` が並ぶと採れるはずの残高が `判定不能` へ落ちていた）。
    """
    return fact.qtrs == 0


def _to_balance(fact: CandidateFact) -> Available[BalanceValue]:
    # select_fact 通過済みなので acceptance は必ずある（無い候補は選択済みで除外）
    if fact.acceptance is None:
        raise ValueError("選択済み fact の acceptance が None です")
    return Available(
        BalanceValue(
            end=fact.end, val=fact.val, scale=fact.scale,
            adopted_tag=fact.tag,
            fact=AdoptedFact(
                tag=fact.tag, unit=fact.unit, accn=fact.accn,
                start=fact.start, end=fact.end,
                acceptance=fact.acceptance,
                # ⚠ 採用した行の `qtrs` をそのまま引き継ぐ（`0` と決め打ち
                # しない）。これで `BalanceValue.__post_init__` の instant 検査が
                # 実際に効く（渡さないと `AdoptedFact.qtrs` の既定値 `None` の
                # 分岐へ落ちて発動しなかった。2026-09-21 の T15 で実測）
                qtrs=fact.qtrs,
            ),
        )
    )


def select_balance(
    *,
    ttm_end: date,
    frames_candidates: Sequence[CandidateFact],
    as_of: datetime,
) -> Available[BalanceValue] | Missing:
    """TTM.end と同日の残高を1件選ぶ、候補列を選別する純粋関数
    （一意化できなければ `判定不能`）。

    ⚠ `NotAcquired` は返さない（設計書 13-1節「`NotAcquired` の扱い」の裁定）。
    DB 読み出しの失敗を表現する責務は、候補を取得する上流
    （`normalize_balance`）へ移る。
    """
    # instant balance だけを対象にする（期間 fact の混入を防ぐ。判別は
    # `_is_instant`＝`qtrs == 0`。方式B の行は start が常に None なので、
    # start だけで見ると期間行まで候補に入る）
    same_day = [
        c for c in frames_candidates
        if _is_instant(c) and c.end == ttm_end
    ]
    selection = select_fact(same_day, as_of=as_of)
    if selection.status is SelectionStatus.SELECTED:
        fact = selection.fact
        if fact is None:
            raise ValueError("SELECTED なのに fact が None です")
        return _to_balance(fact)
    if selection.status is not SelectionStatus.NO_CANDIDATE:
        # 同日候補があるのに一意化できない。逃げ先は無い（方式B では取得経路が
        # 1本しかないので、別経路の値で「決まったこと」にはできない）
        return Missing(MissingKind.UNDETERMINABLE, selection.status.value)

    # ここへ来るのは「同日かつ採用可能な候補が無い」とき。同日行が1本も無い
    # 場合も、あるが form / acceptance で全部除外された場合も同じ扱い
    # （設計 4-1-4-1章「残高の取得経路」手順2）
    return Missing(MissingKind.UNDETERMINABLE, "no_same_day_fact")
