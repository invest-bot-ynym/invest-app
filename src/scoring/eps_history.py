"""年度の 1 株利益（希薄化後）が、いつから知られていたか（純粋関数。設計 30 章）。

`fy_series` は「今の時点で見た年度ごとの値」を返す。過去の日の PER には、その日より後の決算を当てられないので、
提出のたびに選び直した値を返す。値の選び方（修正の提出・同じ提出の中の食い違い）は `select_fy_facts` のまま。
このパッケージ（src/scoring/）は純粋ロジックだけを置く。HTTP・DB・ファイルを import しない。
"""

from dataclasses import dataclass
from datetime import date, datetime
from fractions import Fraction

from src.scoring.fy_series import fy_values
from src.scoring.normalize import FactsProvider, select_fy_facts
from src.scoring.periods import is_full_year
from src.scoring.tag_selection import SPECS

_METRIC = "eps_diluted"


@dataclass(frozen=True)
class EpsKnown:
    """`accepted`（UTC）から後に、いちばん新しい年度の値として知られていた 1 株利益。"""

    accepted: datetime  # この値に替わった時点
    filed: datetime  # この値が載っている提出の時点（株数の基準。`accepted` 以前）
    fiscal_end: date
    value: Fraction


def eps_history(
    provider: FactsProvider, *, as_of: datetime, fye_month: int | None
) -> tuple[EpsKnown, ...]:
    """`as_of` までに替わった順（古い順）。使うタグは、業績の 1 株利益の図と同じもの。"""
    if fye_month is None:
        return ()
    spec = SPECS[_METRIC]
    tag, _ = fy_values(_METRIC, provider, as_of=as_of, fye_month=fye_month)
    if tag is None:
        return ()
    moments = {
        fact.acceptance
        for fact in provider.candidates(taxonomy=spec.taxonomy, tag=tag, unit=spec.unit)
        if is_full_year(fact.qtrs) and fact.acceptance is not None and fact.acceptance <= as_of
    }
    found: list[EpsKnown] = []
    for moment in sorted(moments):
        facts = select_fy_facts(provider, spec, tag, as_of=moment, fye_month=fye_month)
        if not facts:
            continue
        latest = facts[-1]
        assert latest.acceptance is not None  # select_fact は受付の時点がある候補だけを選ぶ
        if found and (found[-1].filed, found[-1].fiscal_end) == (latest.acceptance, latest.end):
            continue
        found.append(
            EpsKnown(moment, latest.acceptance, latest.end, Fraction(latest.val, latest.scale))
        )
    return tuple(found)
