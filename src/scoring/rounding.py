"""最終スコアの丸め（設計 7-4章・7-5章）。

丸める場所を決めておかないと、同じ入力から違う通過銘柄が出る（7-5章）。
このモジュールが持つのは2つだけ:

- `clamp_to_score_range`: Risk 適用後の 0〜100 への丸め込み（7-4章）
- `round_half_up`: 最終スコアの整数への四捨五入（7-5章）

⚠ 組み込みの `round()` を使わない。`round()` は偶数丸めなので
`round(Fraction(1, 2))` が 0 になり、正本の「四捨五入」と食い違う。
⚠ 軸スコアと Base Score はここを通さない（7-5章「丸めない」）。
"""

import math
from fractions import Fraction

# スコアの下限・上限（7-4章）。対象=Rotation Score / Multibagger Score、
# 単位=0〜100の無単位スコア、集計範囲=1銘柄・1評価時点。
SCORE_FLOOR = Fraction(0)
SCORE_CEILING = Fraction(100)


def clamp_to_score_range(value: Fraction) -> Fraction:
    """Risk 適用後の値を 0〜100 へ丸め込む（7-4章）。

    ⚠ ここではまだ整数にしない。整数化は `round_half_up` の仕事（7-5章）。
    """
    if value < SCORE_FLOOR:
        return SCORE_FLOOR
    if value > SCORE_CEILING:
        return SCORE_CEILING
    return value


def round_half_up(value: Fraction) -> int:
    """最終スコアを整数へ四捨五入する（7-5章）。

    ⚠ 0〜100 の範囲内であることを要求する。範囲外が来たのは、
    呼び出し側が 7-4章の丸め込みを先に通していないということなので落とす。
    """
    if not (SCORE_FLOOR <= value <= SCORE_CEILING):
        raise ValueError(f"最終スコアは0〜100の範囲で渡すこと（受け取った値: {value}）")
    return math.floor(value + Fraction(1, 2))
