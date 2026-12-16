"""株価由来の指標値（設計 4-6章・10-17章。Phase 3c-5 計画 F4）。

3c-3 の原値（終値・SMA・RSI・MACD・平均出来高）から、0〜100 へ変換する前の
指標値を作る。⚠ Fraction のまま・丸めない。⚠ 材料が1つでも欠ければ `? データ不足`。
"""

from fractions import Fraction

from src.scoring.values import Available, Datum, Missing, MissingKind

RSI_OVERHEAT = Fraction(70)

# 株価由来の8指標名（計画 F2 の表の順）。METRIC_SPECS・ANCHORS と綴りをそろえる。
# ⚠ ここ（src/scoring）に置く。src/market/price_metric_inputs に置くと
# price_metric_inputs → valuation_inputs → scoring_run → price_metric_inputs の循環 import になる
PRICE_METRICS = (
    "trend",
    "relative_strength",
    "rsi",
    "macd",
    "volume",
    "earnings_yield",
    "fcf_yield",
    "pbr",
)


def _lack(detail: str) -> Missing:
    return Missing(MissingKind.DATA_INSUFFICIENT, detail)


def trend_pct(
    close: Fraction, sma50: Fraction | None, sma200: Fraction | None
) -> Datum[Fraction]:
    """株価・SMA50・SMA200 の3つの乖離の平均（%）。3つの関係を等しく見る（F4）。"""
    if sma50 is None or sma200 is None:
        return _lack("SMA50 または SMA200 が無い（履歴が足りない）")
    gaps = (close / sma50 - 1) + (close / sma200 - 1) + (sma50 / sma200 - 1)
    return Available(gaps / 3 * 100)


def rsi_adjusted(rsi14: Fraction | None) -> Datum[Fraction]:
    """過熱補正後の RSI。70 を超えた分は2倍の速さで減らす（4-6章「過熱も考慮」）。"""
    if rsi14 is None:
        return _lack("RSI が無い")
    if rsi14 <= RSI_OVERHEAT:
        return Available(rsi14)
    return Available(RSI_OVERHEAT - 2 * (rsi14 - RSI_OVERHEAT))


def macd_hist_pct(histogram: Fraction | None, close: Fraction) -> Datum[Fraction]:
    """MACD ヒストグラム ÷ 終値（%）。価格の水準をそろえる（F4）。"""
    if histogram is None:
        return _lack("MACD が無い")
    return Available(histogram / close * 100)


def volume_confirm_pct(
    avg20: Fraction | None,
    avg60: Fraction | None,
    close: Fraction,
    sma50: Fraction | None,
) -> Datum[Fraction]:
    """出来高の増減（%）× Trend の向き（終値と SMA50 の上下）。4-6章「増加そのものを好材料にしない」。"""
    if avg20 is None or avg60 is None or sma50 is None:
        return _lack("平均出来高または SMA50 が無い")
    if avg60 == 0:
        return _lack("60日平均出来高が 0")
    direction = 1 if close > sma50 else (-1 if close < sma50 else 0)
    return Available((avg20 / avg60 - 1) * 100 * direction)
