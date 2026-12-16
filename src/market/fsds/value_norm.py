"""FSDS の `value`（小数文字列）を `(val, scale)` の正規形へ直す（設計書 7-3節）。

`FinancialFact.val` は整数で、**実際の値 = `val / scale`** という規約
（`src/storage/models.py:190-195`）。FSDS の `value` は `1234.0000` のような
小数表記なので、そのまま `int()` に渡せない（EPS は小数で報告される）。

⚠ **処理順そのものが仕様である**（設計書 7-3節）。とくに次の2点は実測に基づく:

- `normalize()` を呼ぶ前に、`as_tuple()` から実効指数を算術的に求める。
  `1E+999999999` に `normalize()` を呼ぶと `decimal.Overflow` でバッチ全体が止まり、
  `1E-999999999` は例外なく `Decimal('0')` へ静かに化ける。
- 未正規化の指数をそのまま判定に使わない。`1.0000000` は未正規化では `e = -7` だが
  実効指数は `0` で、そのまま棄却すると有効な値を捨ててしまう。

不正な値は例外を投げず理由（`ValueDropReason`）を返す。
⚠ **1行の破棄にとどめ、バッチ全体は落とさない**（設計書 7-3節「捨てた行の扱い」）。
"""

from decimal import Decimal, DecimalException, InvalidOperation
from enum import Enum

# SQLite の INTEGER は 8バイトなので、`BigInteger` でも 64bit が上限（規則7）
_INT64_MAX = 2**63 - 1
_INT64_MIN = -(2**63)
# 上限・下限の絶対値の10進桁数（どちらも19桁）
_INT64_MAX_DIGITS = len(str(_INT64_MAX))

# 小数の桁数の上限（規則6）。us-gaap の21タグに6桁を超える小数が要る項目は無い
_MAX_DECIMAL_PLACES = 6
# 正の指数の上限（5-A の2）。64bit の上限は約 9.2×10^18 なので指数だけで超過が確定する
_MAX_EXPONENT = 18


class ValueDropReason(Enum):
    """`value` を `(val, scale)` へ変換できずに1行を捨てた理由。"""

    EMPTY = "empty"                     # value が空（4-4節② 値なし。0 ではない）
    UNPARSABLE = "unparsable"           # Decimal で解析できない
    NOT_FINITE = "not_finite"           # NaN / Infinity
    EXPONENT_TOO_SMALL = "exponent_too_small"   # e < 0 かつ -e > 6（規則6）
    EXPONENT_TOO_LARGE = "exponent_too_large"   # e >= 0 かつ e > 18
    OUT_OF_INT64 = "out_of_int64"       # 展開後に 64bit を超える（規則7）


def normalize_value(text: str) -> tuple[int, int] | ValueDropReason:
    """`value` の文字列を `(val, scale)` へ直す。捨てるときは理由を返す。

    成功なら `(val, scale)` で、実際の値は `val / scale`。
    """
    # 規則1: 空は「値なし」であって 0 ではない（4-4節②）
    stripped = text.strip()
    if not stripped:
        return ValueDropReason.EMPTY

    # 規則1: float を経由せず Decimal で解析する（丸め誤差が入るため）
    try:
        value = Decimal(stripped)
    except InvalidOperation:
        return ValueDropReason.UNPARSABLE

    # 規則2: NaN / Infinity は捨てる
    if not value.is_finite():
        return ValueDropReason.NOT_FINITE

    # 2-A: normalize() を呼ぶ前に、実効指数・実効桁数を算術的に求める
    sign, digits, exponent = value.as_tuple()
    if not isinstance(exponent, int):  # 有限値なら必ず int（型の絞り込み）
        return ValueDropReason.NOT_FINITE

    # 規則5: 係数の桁がすべて 0 ならゼロ。⚠ `0.00` を `(0, 100)` にしない
    if not any(digits):
        return (0, 1)

    trailing_zeros = 0
    for digit in reversed(digits):
        if digit != 0:
            break
        trailing_zeros += 1
    effective_exponent = exponent + trailing_zeros
    effective_digits = len(digits) - trailing_zeros

    # 5-A: 展開の前に指数だけで判定する。⚠ 3 を通過するまで 10**e を計算しない
    exponent_reason = _check_exponent(effective_exponent)
    if exponent_reason is not None:
        return exponent_reason
    if _exceeds_int64_by_digits(sign, digits, effective_exponent, effective_digits):
        return ValueDropReason.OUT_OF_INT64

    # 規則3: 判定を通った値だけ正規化して末尾のゼロを外す
    # （`1.50` と `1.5` を別物にしないため）。
    # ⚠ 想定外の値でも1行の破棄にとどめる
    try:
        normalized = value.normalize()
    except DecimalException:
        # 2-A で弾いた範囲なので到達しない想定。指数の向きで理由を分ける
        return (
            ValueDropReason.EXPONENT_TOO_LARGE
            if effective_exponent >= 0
            else ValueDropReason.EXPONENT_TOO_SMALL
        )

    normalized_sign, normalized_digits, normalized_exponent = normalized.as_tuple()
    if not isinstance(normalized_exponent, int):  # 同上（型の絞り込み）
        return ValueDropReason.NOT_FINITE

    # 5-A: 同じ判定を正規化後の指数へもう一度当てる（規則4 を巻き戻さない）
    exponent_reason = _check_exponent(normalized_exponent)
    if exponent_reason is not None:
        return exponent_reason

    # 規則4: 指数で場合分けする。⚠ 「小数点以下の桁数」で考えない
    coefficient = int("".join(str(digit) for digit in normalized_digits))
    if normalized_sign == 1:  # ⚠ 符号を落とさない
        coefficient = -coefficient
    if normalized_exponent >= 0:
        # `normalize()` は末尾ゼロ付きの整数を正の指数へ寄せる（`1000` → `1E+3`）
        val = coefficient * 10**normalized_exponent
        scale = 1
    else:
        val = coefficient
        scale = 10 ** (-normalized_exponent)

    # 規則7: 展開後の最終確認
    if not _INT64_MIN <= val <= _INT64_MAX:
        return ValueDropReason.OUT_OF_INT64
    return (val, scale)


def _check_exponent(exponent: int) -> ValueDropReason | None:
    """5-A の判定1・2（指数だけを見る）。落ちないなら `None`。"""
    # 1: 小数の桁数が上限を超える（規則6 と同じ上限を前倒しで当てる）
    if exponent < 0 and -exponent > _MAX_DECIMAL_PLACES:
        return ValueDropReason.EXPONENT_TOO_SMALL
    # 2: 指数だけで 64bit 超過が確定する
    if exponent >= 0 and exponent > _MAX_EXPONENT:
        return ValueDropReason.EXPONENT_TOO_LARGE
    return None


def _exceeds_int64_by_digits(
    sign: int,
    digits: tuple[int, ...],
    effective_exponent: int,
    effective_digits: int,
) -> bool:
    """5-A の判定3。結果の10進桁数から 64bit 超過を判定する。

    ⚠ **`10**e` を計算せずに判定する**（判定3 を通過するまで展開しない規定）。
    桁数が上限と同じときだけ、上限の絶対値と桁の並びを文字列で比較する
    （どちらも先頭が 0 でない同じ長さなので、辞書順比較が数値の比較と一致する）。
    """
    padding = max(effective_exponent, 0)
    total_digits = effective_digits + padding
    if total_digits > _INT64_MAX_DIGITS:
        return True
    if total_digits < _INT64_MAX_DIGITS:
        return False
    limit = _INT64_MIN if sign == 1 else _INT64_MAX
    magnitude = "".join(str(digit) for digit in digits[:effective_digits]) + "0" * padding
    return magnitude > str(abs(limit))
