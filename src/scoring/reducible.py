"""還元可能な TTM（設計 10-9-1章）。

Red Flag は成立すると減点するので、導出値の誤りがそのまま評価を下げる。
10-9-1章は「還元可能な TTM なら `derived` を含んでいても Red Flag の判定に使う。
還元可能でない TTM を使う Red Flag は `判定不能` とする」と定めた。

⚠ **旧暫定規則（derived が1つでも混ざれば判定不能）を復活させない。**
10-9-1章が明示的に却下している——TTM の窓が会計年度と一致するのは年に1回
だけなので、旧規則では「季節によって Red Flag が死ぬ制度」になる。
実測では「黒字→赤字」を判定できる銘柄が 3,213件 → 178件まで痩せた。
⚠ **`FcfTtm.has_derived` をここで使わない**（あれは旧規則の名残）。

10-9-1章の要求のうち、`TtmValue` では ここで見るのは **unit の4四半期またぎの
統一だけ**（採用タグの統一は `TtmValue.__post_init__` が既に見ている）。
`FcfTtm` は `adopted_tag` を持たずタグを一切見ないので、`is_reducible_fcf` では
**unit と採用タグの両方**をここで見る。残りは既存の検証で満たされている:

- 3種の由来のいずれか → `SourceKind` はこの3値しか無い
- 期間検査に合格 → 合格したものだけが `QuarterValue` になる
- 4本・end 厳密昇順・scale 統一 → `TtmValue.__post_init__` / `FcfTtm.__post_init__`
- 系列の連続性 → `normalize.assemble_ttms` / `build_fcf_ttm`

⚠ `QuarterValue.__post_init__` が見る unit の統一は**1四半期の中**の inputs だけで、
4四半期をまたいだ統一は誰も見ていない。だからここで見る。
"""

from src.scoring.fcf import FcfTtm
from src.scoring.provenance import QuarterValue, TtmValue


def _units(quarters: tuple[QuarterValue, ...]) -> set[str]:
    return {fact.unit for quarter in quarters for fact in quarter.inputs}


def _tags(quarters: tuple[QuarterValue, ...]) -> set[str]:
    return {fact.tag for quarter in quarters for fact in quarter.inputs}


def is_reducible_ttm(ttm: TtmValue) -> bool:
    """TTM が還元可能か（10-9-1章）。

    | 10-9-1章の要求 | `TtmValue` 側 | ここ |
    |---|---|---|
    | 4本・end 厳密昇順・scale 統一 | `__post_init__` | — |
    | 採用タグの統一 | `__post_init__`（`adopted_tag` と照合） | — |
    | 系列の連続性 | `normalize.assemble_ttms` | — |
    | `unit` の4本またぎ統一 | 見ていない | **見る** |

    ⚠ **この対照表を省かない。** `FcfTtm` は別の型で検証内容も違うのに、
    `TtmValue` で確認した内容がそちらにも当てはまると思い込んで穴を作った
    （2026-09-16。タグ統一の検査が漏れていた）。
    """
    return len(_units(ttm.quarters)) == 1


def is_reducible_fcf(ttm: FcfTtm) -> bool:
    """FCF (TTM) が還元可能か（10-9-1章の合成指標の規則）。

    ⚠ 営業CF と CapEx の**両方**を見る。片方だけでは足りない。

    ⚠ **`FcfTtm` は `TtmValue` と別の型で、検証している内容も違う。**
    `TtmValue.__post_init__` は採用タグの統一を検証するが、
    `FcfTtm` は `adopted_tag` を持たず、タグを一切見ない（`fcf.py` の `FcfTtm.__post_init__`）。
    だからここで見る。

    | 10-9-1章の要求 | `FcfTtm` 側 | ここ |
    |---|---|---|
    | 4本・end 厳密昇順・scale 統一 | `__post_init__` | — |
    | 系列の連続性 | `__post_init__`（`is_consecutive_on_grid`） | — |
    | `unit` の4本またぎ統一 | 見ていない | **見る** |
    | 採用タグの統一 | 見ていない | **見る** |
    """
    operating = tuple(quarter.operating_cf for quarter in ttm.quarters)
    # ⚠ CapEx の QuarterValue は capex.raw にある（fcf.py:62-70）。
    capex = tuple(quarter.capex.raw for quarter in ttm.quarters)

    # unit は営業CF と CapEx をまたいで1つ（同じ通貨で組む）。
    if len(_units(operating) | _units(capex)) != 1:
        return False

    # ⚠ タグは構成要素ごとに見る。営業CF と CapEx は別のタグなので、
    # unit のようにまとめると必ず2種類になり、検査が成立しない。
    return len(_tags(operating)) == 1 and len(_tags(capex)) == 1
