"""平均株主資本（ROE の分母。正本 4-3-1章 1604〜1637行）。

2026-09-23 に ROE の分母を普通株主資本から株主資本合計へ変更した（計画 N1・N3）。
期首・期末は `normalize_balance` が返す `BalanceValue`（株主資本合計）で受け取る。
end 一致の検査・たすき掛けの平均・64bit 超えの扱いは、変更前の
`common_equity.average_common_equity` の規則をそのまま引き継いでいる。

このパッケージ（src/scoring/）は純粋ロジックだけを置く。
HTTP・DB・ファイルを import しない。
"""

from dataclasses import dataclass

from src.scoring.periods import opening_balance_end
from src.scoring.provenance import BalanceValue, TtmValue, check_scale, check_val
from src.scoring.rescale import RescaleOverflow, check_int64_result, check_scale_result
from src.scoring.values import Available, Missing, MissingKind


@dataclass(frozen=True)
class AverageEquityValue:
    """平均株主資本。期首・期末の両方を由来として保持する（正本 4-3-1章 1604〜1637行）。

    2026-09-23 に ROE の分母を普通株主資本から株主資本合計へ変更（計画 N1・N3）。

    ⚠ opening / closing は scale が違いうるので、実額（val / scale）へ
    換算してから平均する。単純に「元の scale × 2」と決め打ちしない。
    """

    opening: BalanceValue
    closing: BalanceValue
    val: int
    scale: int

    def __post_init__(self) -> None:
        check_val(self.val)
        check_scale(self.scale)
        expected_val = (
            self.opening.val * self.closing.scale + self.closing.val * self.opening.scale
        )
        if self.val != expected_val:
            raise ValueError(
                f"valが期首・期末の実額換算後の合計と一致しません: "
                f"val={self.val} 期待値={expected_val}"
            )
        expected_scale = 2 * self.opening.scale * self.closing.scale
        if self.scale != expected_scale:
            raise ValueError(
                f"scaleが2×期首scale×期末scaleと一致しません: "
                f"scale={self.scale} 期待値={expected_scale}"
            )


def average_stockholders_equity(
    *,
    opening: Available[BalanceValue] | Missing,
    closing: Available[BalanceValue] | Missing,
    ttm: TtmValue,
) -> Available[AverageEquityValue] | Missing:
    """平均株主資本を導出する（正本 4-3-1章「平均普通株主資本」1604〜1637行）。

    2026-09-23 に ROE の分母を普通株主資本から株主資本合計へ変更（計画 N1・N3）。

    平均株主資本 = (TTM期首株主資本 + TTM期末株主資本) ÷ 2。
    期首・期末それぞれの残高日付が対応する期間項目と一致することを、
    ここで検査する（許容差0日。呼び出し側へ委譲しない。初版は期首の検査を
    Task 9 へ委譲していて、検査が抜けたまま実装される穴があった）。

    - **期末** = TTM を構成する最新四半期（`ttm.quarters[-1]`）の `end` と一致
    - **期首** = TTM を構成する最古四半期（`ttm.quarters[0]`）の1つ前の
      決算期末グリッド点。⚠ **`opening_balance_end` が計算する
      （旧 `ttm.quarters[0].start - timedelta(days=1)` の置き換え。
      設計 6-0節）。**

    `opening` / `closing` が `Missing` のときは、受け取った `Missing` の
    `kind` / `detail` をそのまま伝播せず、新しい `Missing(DATA_INSUFFICIENT, ...)`
    を作って返す（呼び出し元の欠損理由をそのまま通すと、「期首・期末が揃わない」
    というこの関数固有の理由と混ざって読み違える）。

    ⚠ **`NotAcquired` はここへ渡さない**（呼び出し側が伝播させる）。
    ⚠ 平均が0以下でもここでは弾かない。`ROE算出対象外`（`NOT_APPLICABLE`）の
    判定は `denominator.py` の平均株主資本のロールが担う。
    """
    if not isinstance(opening, Available) or not isinstance(closing, Available):
        return Missing(MissingKind.DATA_INSUFFICIENT, "TTM期首またはTTM期末の株主資本が欠損")

    opening_value = opening.value
    closing_value = closing.value

    expected_closing_end = ttm.quarters[-1].end
    if closing_value.end != expected_closing_end:
        return Missing(
            MissingKind.DATA_INSUFFICIENT,
            "TTM期末の株主資本のendがTTM最新四半期のendと一致しません",
        )
    oldest = ttm.quarters[0]
    expected_opening_end = opening_balance_end(oldest.end, fye_month=oldest.fye_month)
    if opening_value.end != expected_opening_end:
        return Missing(
            MissingKind.DATA_INSUFFICIENT,
            "TTM期首の株主資本のendがTTM最古四半期のstartの前日と一致しません",
        )

    # ⚠ たすき掛けなので、各項が 64bit に収まっても積と和は超えうる
    # （計画 D17。2026-09-21 の同型の横断列挙で見つけた）
    val = opening_value.val * closing_value.scale + closing_value.val * opening_value.scale
    scale = 2 * opening_value.scale * closing_value.scale
    try:
        check_int64_result(val, what="期首・期末の株主資本を通分した和")
        check_scale_result(scale, what="期首・期末の株主資本を通分したscale")
    except RescaleOverflow as exc:
        return Missing(
            MissingKind.DATA_INSUFFICIENT,
            f"期首・期末の株主資本を通分すると64bitを超えます: {exc}",
        )
    return Available(
        AverageEquityValue(opening=opening_value, closing=closing_value, val=val, scale=scale)
    )
