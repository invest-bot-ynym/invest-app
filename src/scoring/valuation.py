"""バリュエーション指標の原値（設計 4-5章・4-5-1章・4-5-2章・4-1-9章。Phase 3c-4）。

⚠ 0〜100 へ変換する前の原値だけ。変換点と PBR のセクター内比較は 10-17章（3c-5）。
⚠ 赤字を `? データ不足` にしない（4-5-1章）。`NotAcquired` を `Missing` へ変えない。
⚠ Fraction のまま返し、丸めない。
"""

from fractions import Fraction

from src.scoring.values import (
    Available,
    Datum,
    Missing,
    MissingKind,
    NotAcquired,
    propagate_not_acquired,
)


def _blocked(*datums: Datum[object]) -> Missing | NotAcquired | None:
    """待ったをかける入力を返す（NotAcquired → 最初の Missing の順。metrics._combine と同じ規則）。"""
    na = propagate_not_acquired(*datums)
    if na is not None:
        return na
    for datum in datums:
        if isinstance(datum, Missing):
            return datum
    return None


def _value(datum: Datum[Fraction]) -> Fraction:
    """_blocked を通過した入力の値を取り出す（型を絞るため。通過していなければ契約違反）。"""
    if not isinstance(datum, Available):
        raise ValueError(f"Available でない入力が素通りしました: {datum!r}")
    return datum.value


def market_cap(close: Fraction, shares: Datum[int]) -> Datum[Fraction]:
    """時価総額 = 評価日の終値 × 発行済株式数（4-1-9章）。"""
    blocked = _blocked(shares)
    if blocked is not None:
        return blocked
    if not isinstance(shares, Available):
        raise ValueError(f"Available でない株数が素通りしました: {shares!r}")
    return Available(close * shares.value)


def earnings_yield_pct(eps: Datum[Fraction], close: Fraction) -> Datum[Fraction]:
    """Earnings Yield（%）= Diluted EPS（直近FY）÷ 終値 × 100。EPS = 0 は算出対象外（4-5-1章）。"""
    blocked = _blocked(eps)
    if blocked is not None:
        return blocked
    value = _value(eps)
    if value == 0:
        return Missing(MissingKind.NOT_APPLICABLE, "Diluted EPS が 0")
    return Available(value / close * 100)


def per(eps: Datum[Fraction], close: Fraction) -> Datum[Fraction]:
    """PER（倍・表示用）= 終値 ÷ Diluted EPS（直近FY）。EPS ≤ 0 は算出対象外（4-5-2章）。"""
    blocked = _blocked(eps)
    if blocked is not None:
        return blocked
    value = _value(eps)
    if value <= 0:
        return Missing(MissingKind.NOT_APPLICABLE, "Diluted EPS が 0 以下")
    return Available(close / value)


def fcf_yield_pct(fcf: Datum[Fraction], market_cap: Datum[Fraction]) -> Datum[Fraction]:
    """FCF Yield（%）= FCF（TTM）÷ 時価総額 × 100。0 と負はそのまま保持（4-5-1章）。"""
    blocked = _blocked(fcf, market_cap)
    if blocked is not None:
        return blocked
    return Available(_value(fcf) / _value(market_cap) * 100)


def pbr(stockholders_equity: Datum[Fraction], market_cap: Datum[Fraction]) -> Datum[Fraction]:
    """PBR（倍）= 時価総額 ÷ 株主資本合計（2026-09-24 ynym 裁定。優先株を含む一般形）。
    資本 ≤ 0 は算出対象外。
    """
    blocked = _blocked(stockholders_equity, market_cap)
    if blocked is not None:
        return blocked
    equity = _value(stockholders_equity)
    if equity <= 0:
        return Missing(MissingKind.NOT_APPLICABLE, "株主資本が 0 以下")
    return Available(_value(market_cap) / equity)


# 時価総額が正であることは、終値 > 0 と `shares_outstanding_at` の「正の値」規則で保証される。
# `market_cap` の 0 除算は起きない。
