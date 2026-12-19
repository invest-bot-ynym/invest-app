"""表示ラベルの集約先。view と storage の両方が使うため domain に置く。

**表示に出る日本語はここに集める。** 散らすと改名のたびに拾い漏れが出る
（設計書 6-1）。内部名（enum 値・CSS トークン名）は英語のまま変えない。
"""

from src.domain.types import Classification, EntryPriceSource, SatelliteStrategy

CLASSIFICATION_LABEL: dict[Classification, str] = {
    Classification.CORE: "長期保有",
    Classification.SATELLITE: "戦略運用",
}

STRATEGY_LABEL: dict[SatelliteStrategy, str] = {
    SatelliteStrategy.ROTATION: "乗換戦略",
    SatelliteStrategy.MULTIBAGGER: "育成戦略",
}

# 買値の出どころの表示名。約定以外は「参考」の印を付け、実際に買った値段と見分けられるようにする
ENTRY_PRICE_SOURCE_LABEL: dict[EntryPriceSource, str] = {
    EntryPriceSource.FILL: "約定",
    EntryPriceSource.LEGACY_AVERAGE: "旧平均単価（参考）",
    EntryPriceSource.CLOSE_REFERENCE: "終値（参考）",
    EntryPriceSource.UNKNOWN: "不明（参考）",
}

# 明朝の見出し（`.screen-head__title`）に出る文言。
# ⚠ ここへ集めるのは、見出し用フォントのサブセットが拾える場所を1つに保つため。
# ルート（app.py）へ直接書くと `tools/subset_font.py` の収集先から外れ、
# **その文言だけ豆腐（□）になる**（2026-09-10 の再レビューで判明）。
INSTRUMENT_FORM_TITLE: dict[str, str] = {
    "new_holding": "銘柄を登録する",
    "new_candidate": "要調査銘柄を追加する",
    "edit_holding": "銘柄を編集する",
    "edit_candidate": "要調査銘柄を編集する",
}


def chip_label(
    classification: Classification, strategy: SatelliteStrategy | None
) -> str:
    """銘柄カードの区分チップの文言。

    サテライトは戦略名を出し、「戦略運用」は出さない。「戦略」の字が
    上位区分を示すので階層は読める（設計書 3-4）。
    「戦略運用」を使うのは運用構成カードの凡例だけ。
    """
    if strategy is None:
        return CLASSIFICATION_LABEL[classification]
    return STRATEGY_LABEL[strategy]
