"""成長性の3指標を計算する（3b-2 Task 6。正本 4-2章 1500〜1584行）。

- 比べる期間は指標ごとに違う（正本 4-2章 1556〜1558行）。
  売上高・営業利益は 1年前TTM と 直近TTM、Diluted EPS は 前FY と 直近FY
- 非正値処理の表（正本 4-2-1章 1563〜1572行）を当てるのは
  **Diluted EPS と営業利益だけ**。⚠ **Revenue には当てない**（正本 1583行）。
  前年TTM Revenue が0以下のときの扱いは 4-1-10章 957〜959行（`? データ不足`）
- ⚠ **`NORMAL` 以外を `Missing(NOT_APPLICABLE, ...)` へ畳まない。**
  7状態は 3b-3 が 5-3-2章の固定点へ変換するので、型で復元できる必要がある
  （`GrowthTransition` のまま `Available` で返す）

このパッケージ（src/scoring/）は純粋ロジックだけを置く。
HTTP・DB・ファイルを import しない。
"""

from fractions import Fraction

from src.scoring.denominator import DenominatorRole, check_denominator
from src.scoring.metric_value import (
    GrowthState,
    GrowthTransition,
    MetricInput,
    MetricOutcome,
    MetricValue,
    Provenance,
)
from src.scoring.normalize import FyValue
from src.scoring.provenance import TtmValue
from src.scoring.values import Available

# 指標キーの文字列。正本に規定が無いため監督が確定した（2026-09-15 監督裁定）。
# `MetricValue.metric` / `GrowthTransition.metric` へそのまま載る
REVENUE_GROWTH = "revenue_growth"
EPS_GROWTH = "eps_growth"
OPERATING_INCOME_GROWTH = "operating_income_growth"


def _check_ttm(value: MetricInput[TtmValue], role: str) -> None:
    """由来が TtmValue かを実行時にも確かめる。

    ⚠ **計画（docs/plans/2026-09-11-3b2-metrics.md 663行）が実行時検査を明示的に
    求めたのは `eps_growth` の `FyValue` だけ。** TTM 側は対称性のために足した
    （2026-09-15 監督裁定）。
    ⚠ 既存の流儀に合わせて `ValueError` を送出する（`provenance.py` の
    `check_val` が手本。`TypeError` や `assert` にしない）。
    """
    if not isinstance(value.provenance, TtmValue):
        raise ValueError(
            f"{role} の provenance は TtmValue にしてください: "
            f"{type(value.provenance).__name__}"
        )


def _check_fy(value: MetricInput[FyValue], role: str) -> None:
    """由来が FyValue かを実行時にも確かめる（計画 663行が求める検査）。

    型注釈だけでは実行時に守られない（mypy を通らない呼び出しでも動いてしまう）。
    Diluted EPS は FY 同士でしか比べない（正本 1557行）ので、ここで弾く。
    """
    if not isinstance(value.provenance, FyValue):
        raise ValueError(
            f"{role} の provenance は FyValue にしてください: "
            f"{type(value.provenance).__name__}"
        )


def _yoy(prior: MetricInput[Provenance], current: MetricInput[Provenance]) -> Fraction:
    """YoY 成長率 =（当年実額 − 前年実額）÷ 前年実額（実額 = val / scale）。

    ⚠ **`ratio_of` は使えない。** あちらは「当年 ÷ 前年」という比であって
    成長率ではない。`Fraction` で厳密に計算し、scale の違いはここで吸収する。
    """
    prior_amount = Fraction(prior.val, prior.scale)
    current_amount = Fraction(current.val, current.scale)
    return (current_amount - prior_amount) / prior_amount


def classify_growth(
    prior: MetricInput[Provenance], current: MetricInput[Provenance]
) -> GrowthState:
    """前年・当年から状態を決める（正本 4-2-1章 1563〜1572行の表8行）。

    条件は表の上から順に評価し、最初に当たった行を採る（正本 1560行）。
    ⚠ **前年の符号で3つに分けてから当年を見る**（正本 1561行）。
    ⚠ **`前年 ≤ 0` とまとめない**（正本 1578〜1580行。`= 0` は分母0で率が定義できず、
    `< 0` は率は定義できるが符号の意味が反転する。まとめると 6・7 が 3・4 と重なる）。

    ⚠ **実額で比べる**（実額 = val / scale）。`val` をそのまま比べると、
    scale の違う入力（`-100/scale=1` と `-500/scale=10`）で赤字縮小を拡大と
    取り違える。`check_scale`（provenance.py）が scale ≥ 1 を保証するので、
    両辺へ相手の scale を掛けても不等号の向きは変わらない。
    符号の判定も同じ理由で `val` の符号だけ見れば足りる。
    """
    if prior.val > 0:
        # 表1・表2: 前年 > 0
        return GrowthState.NORMAL if current.val > 0 else GrowthState.PROFIT_TO_LOSS
    if prior.val < 0:
        # 表3〜表5b: 前年 < 0
        if current.val > 0:
            return GrowthState.LOSS_TO_PROFIT
        if current.val == 0:
            return GrowthState.LOSS_TO_BREAKEVEN
        # ⚠ **5a と 5b の境目は `≥`**（正本 1574〜1576行）。赤字幅が前年と同額なら
        # 「改善していない」ので 5b。`<` と `>` だけで書くと同額がどの行にも当たらない
        if abs(current.val) * prior.scale < abs(prior.val) * current.scale:
            return GrowthState.LOSS_NARROWED
        return GrowthState.LOSS_FLAT_OR_WIDENED
    # 表6・表7: 前年 = 0
    if current.val > 0:
        return GrowthState.ZERO_TO_PROFIT
    return GrowthState.ZERO_TO_NONPOSITIVE


def _growth_by_state(
    metric: str, prior: MetricInput[Provenance], current: MetricInput[Provenance]
) -> MetricOutcome:
    """非正値処理の表を当てて結果を組む（Diluted EPS と営業利益の共通処理）。

    `NORMAL` だけが比率の出る経路（`MetricValue`）。それ以外は状態を
    `GrowthTransition` のまま返す。⚠ **`Missing` へ畳まない**（正本 1582行の
    固定点変換を 3b-3 が行うため、状態を型で残す必要がある）。
    """
    state = classify_growth(prior, current)
    inputs = (prior, current)
    if state is GrowthState.NORMAL:
        return Available(
            MetricValue(metric=metric, ratio=_yoy(prior, current), inputs=inputs)
        )
    return Available(GrowthTransition(metric=metric, state=state, inputs=inputs))


def revenue_growth(
    *, prior: MetricInput[TtmValue], current: MetricInput[TtmValue]
) -> MetricOutcome:
    """売上高成長率（1年前TTM → 直近TTM。ウェイト40%）。

    ⚠ **`classify_growth` を呼ばない。** 非正値処理の表は Diluted EPS と
    営業利益にだけ適用する（正本 1583行）。Revenue の分母は 4-1-10章
    957〜959行の規則（`DenominatorRole.PRIOR_REVENUE_TTM`）で、
    前年TTM が0以下なら `? データ不足` を返す（`算出対象外` にはしない）。
    """
    _check_ttm(prior, "prior")
    _check_ttm(current, "current")
    missing = check_denominator(DenominatorRole.PRIOR_REVENUE_TTM, prior)
    if missing is not None:
        return missing
    return Available(
        MetricValue(
            metric=REVENUE_GROWTH, ratio=_yoy(prior, current), inputs=(prior, current)
        )
    )


def operating_income_growth(
    *, prior: MetricInput[TtmValue], current: MetricInput[TtmValue]
) -> MetricOutcome:
    """営業利益成長率（1年前TTM → 直近TTM。ウェイト25%）。

    非正値処理の表（正本 4-2-1章）を当てる指標のひとつ（正本 1583行）。
    """
    _check_ttm(prior, "prior")
    _check_ttm(current, "current")
    return _growth_by_state(OPERATING_INCOME_GROWTH, prior, current)


def eps_growth(
    *, prior: MetricInput[FyValue], current: MetricInput[FyValue]
) -> MetricOutcome:
    """Diluted EPS 成長率（前FY → 直近FY。ウェイト35%）。

    ⚠ **TTM ではなく FY 同士で比べる**（正本 1549行・1557行）。
    非正値処理の表（正本 4-2-1章）を当てる指標のひとつ（正本 1583行）。
    """
    _check_fy(prior, "prior")
    _check_fy(current, "current")
    return _growth_by_state(EPS_GROWTH, prior, current)
