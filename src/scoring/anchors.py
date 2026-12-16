"""絶対評価の固定Anchor と線形補間（設計 5-3章・5-3-1章）。

⚠ **アンカーは分布から機械的に決めたものではない**（正本 5-3章）。
経済的な意味から置き、実データ分布で妥当性を確認する順で決まっている
（10-1章。2026-08-25 に財務分は確定済み）。
**分布のパーセンタイルをそのままアンカーにすると相対評価と同じものになる**ので、
この表を実データから再計算して置き換えてはならない。

⚠ **Fraction で持つ。** 7-5章が「3b-3 の出力は丸めない」と定めているため、
float へ落とすと 50/50 合成の等価性が壊れる。

⚠ **値は `(0点の値, 100点の値)`。低いほど良い指標は 0点側が大きい**（3c-5 F3。
例: `pbr` は `(10, 1)`）。`clamp_for_ranking`・`absolute_score` はタプルの大小順に
依存せず、値の大小で上下端を決める。
"""

from fractions import Fraction

# 設計 5-3章の表そのまま。変更するときは必ず正本を先に直す。
# 値は構成比率（-20% は Fraction(-1, 5)）。株価由来（3c-5）は原値の単位（% や倍）そのまま。
ANCHORS: dict[str, tuple[Fraction, Fraction]] = {
    # 収益性（4-3章）
    "operating_margin": (Fraction(-1, 5), Fraction(1, 4)),    # -20% → +25%
    "net_margin": (Fraction(-1, 5), Fraction(1, 5)),          # -20% → +20%
    "return_on_equity": (Fraction(-1, 5), Fraction(1, 4)),    # -20% → +25%
    # 財務健全性（4-4章）
    "fcf_margin": (Fraction(-1, 5), Fraction(1, 4)),          # -20% → +25%
    "equity_ratio": (Fraction(0), Fraction(7, 10)),           # 0% → 70%
    "current_ratio": (Fraction(1), Fraction(2)),              # 1.0 → 2.0（5-3-1章）
    # 成長性（4-2章）
    "revenue_growth": (Fraction(-1, 10), Fraction(3, 10)),    # -10% → +30%
    "operating_income_growth": (Fraction(-3, 10), Fraction(1, 2)),  # -30% → +50%
    "eps_growth": (Fraction(-3, 10), Fraction(1, 2)),         # -30% → +50%
    # バリュエーション（4-5-1章・10-17章 F3）
    "earnings_yield": (Fraction(-5), Fraction(10)),           # -5% → +10%（PER10倍相当）
    "fcf_yield": (Fraction(-5), Fraction(10)),                # -5% → +10%
    "pbr": (Fraction(10), Fraction(1)),                       # 10倍 → 1倍（低いほど良い）
    # Technical（4-6章・10-17章 F3）
    "trend": (Fraction(-15), Fraction(15)),                   # -15% → +15%
    "relative_strength": (Fraction(-20), Fraction(20)),       # -20pt → +20pt
    "rsi": (Fraction(30), Fraction(70)),                      # 30 → 70
    "macd": (Fraction(-1), Fraction(1)),                      # -1% → +1%
    "volume": (Fraction(-30), Fraction(30)),                  # -30% → +30%
}


def clamp_for_ranking(metric: str, ratio: Fraction) -> Fraction:
    """相対評価へ渡す値を Anchor の範囲へ Clamp する（設計 5-3-1章）。

    ⚠ **絶対評価だけ Clamp して相対評価に生値を渡さないこと。**
    正本は Current Ratio について「相対へ渡す入力も `min(Current Ratio, 2.0)`」と定め、
    「この扱いは Clamp を持つ他の指標にも同じく当てはまる」と続けている。
    全指標が両端 Clamp を持つので、ここでは全指標へ一様に掛ける。

    ⚠ **低いほど良い指標は `ANCHORS` のタプルが `(大, 小)` の順になる**
    （`pbr` は `(10, 1)`）。上下端はタプルの並び順ではなく値の大小で決める。
    """
    low, high = ANCHORS[metric]
    lower_bound, upper_bound = (low, high) if low <= high else (high, low)
    if ratio < lower_bound:
        return lower_bound
    if ratio > upper_bound:
        return upper_bound
    return ratio


def absolute_score(metric: str, ratio: Fraction) -> Fraction:
    """生値を 0〜100 の絶対評価へ変換する（設計 5-3章）。

    固定Anchor 間の線形補間。下端以下は0点、上端以上は100点へ Clamp。
    ⚠ 丸めない（7-5章）。
    """
    low, high = ANCHORS[metric]
    clamped = clamp_for_ranking(metric, ratio)
    # Anchor の上下端が一致する指標は現状無い。将来足すならゼロ除算になるので明示的に止める
    if high == low:
        raise ValueError(f"{metric}: Anchor の上端と下端が同じです")
    return Fraction(100) * (clamped - low) / (high - low)
