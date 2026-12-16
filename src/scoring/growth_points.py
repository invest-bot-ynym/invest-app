"""成長率が計算できないときの固定点（設計 5-3-2章）。

⚠ **例外処理ではなく主要経路である**（正本 5-3-2章）。
特に Diluted EPS 成長率では常に一定数がここを通る（10-1章で確認済み）。

⚠ **固定点は相対評価と合成しない。** 5-1章の 50%＋50% は
「通常の YoY を計算できた銘柄」にだけ適用される。
したがって同じ指標の中に「合成値」と「固定点」が混在する。
母集団に入るのは通常計算できた銘柄だけ（5-2章）。
"""

from fractions import Fraction

from src.scoring.metric_value import GrowthState

# 設計 5-3-2章の表そのまま。4-2-1章の状態遷移表と1対1で対応する。
# 変更するときは必ず正本を先に直す。
GROWTH_FIXED_POINTS: dict[GrowthState, Fraction] = {
    GrowthState.PROFIT_TO_LOSS: Fraction(10),          # 表2: 黒字→赤字
    GrowthState.LOSS_TO_PROFIT: Fraction(75),          # 表3: 赤字→黒字（⚠ 満点にしない）
    GrowthState.LOSS_TO_BREAKEVEN: Fraction(60),       # 表4: 赤字→収支均衡
    GrowthState.LOSS_NARROWED: Fraction(55),           # 表5a: 赤字継続・幅縮小
    GrowthState.LOSS_FLAT_OR_WIDENED: Fraction(20),    # 表5b: 赤字継続・横ばい/拡大
    GrowthState.ZERO_TO_PROFIT: Fraction(55),          # 表6: 前期0→当期が正
    GrowthState.ZERO_TO_NONPOSITIVE: Fraction(20),     # 表7: 前期0→当期が0以下
}


def growth_fixed_point(state: GrowthState) -> Fraction:
    """状態遷移に対応する固定点を返す（線形補間しない）。"""
    if state is GrowthState.NORMAL:
        raise ValueError(
            "NORMAL は比率が出る経路（MetricValue）です。固定点にしてはいけません"
        )
    return GROWTH_FIXED_POINTS[state]
