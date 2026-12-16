"""分母の非正値判定（3b-2 Task 3）。

正本 4-1-10章（914〜960行）と 4-1-10-1章（962〜1040行）。
⚠ 分母ごとに扱いが違う。「0以下はデータ不足」とまとめない
（正本 929〜939行の表。特に `REVENUE_TTM` と `PRIOR_REVENUE_TTM` は
別の役なので扱いが違う。957〜960行「成長率の分母」）。

Current Liabilities（Current Ratio の分母）だけは基本規則から外れるため、
`DenominatorRole` に含めず `classify_current_liabilities` で別に判定する
（正本 4-1-10-1章）。

このパッケージ（src/scoring/）は純粋ロジックだけを置く。
HTTP・DB・ファイルを import しない。
"""

from datetime import date
from enum import Enum
from typing import assert_never

from src.scoring.metric_value import MetricInput, Provenance
from src.scoring.provenance import BalanceValue
from src.scoring.tag_selection import SPECS
from src.scoring.values import Missing, MissingKind

# 4-1-10-1章の所定条件が定める採用タグ（正本 968〜976行の項目1「採用した accn」の
# 前提となるタグそのもの）。
_ZERO_LIABILITIES_TAG = "LiabilitiesCurrent"


class DenominatorRole(Enum):
    """3b-2 対象の分母4行（正本 929〜939行の表のうち、この段で要る行だけ）。

    ⚠ 4-5 バリュエーションの分母（発行済株式数・時価総額・確定終値・
    Diluted EPS）は 3c の対象なのでここに含めない。
    ⚠ Current Liabilities（Current Ratio の分母）もここに含めない
    （基本規則から外れるため。`classify_current_liabilities` が別に判定する）。
    """

    REVENUE_TTM = "revenue_ttm"  # 利益率の分母（直近TTM）
    PRIOR_REVENUE_TTM = "prior_revenue_ttm"  # 売上高成長率の分母（前年TTM）。扱いが違う
    TOTAL_ASSETS = "total_assets"
    # ROE の分母。2026-09-23 に普通株主資本から株主資本合計へ変更（計画 N3）
    AVERAGE_STOCKHOLDERS_EQUITY = "average_stockholders_equity"


def check_denominator(
    role: DenominatorRole, value: MetricInput[Provenance]
) -> Missing | None:
    """分母が正かを判定する（正本 4-1-10章 929〜939行の表）。

    正の分母なら None を返し、呼び出し側は通常の比率計算（`ratio_of`）へ進む。
    """
    val = value.val
    match role:
        case DenominatorRole.REVENUE_TTM:
            if val == 0:
                return Missing(MissingKind.NOT_APPLICABLE, "Revenue(TTM)が0")
            if val < 0:
                return Missing(
                    MissingKind.DATA_INSUFFICIENT, "Revenue(TTM)が負", needs_review=True
                )
            return None
        case DenominatorRole.PRIOR_REVENUE_TTM:
            # 正本 957〜959行の例外: 前年TTM Revenueが0以下でも `算出対象外` にはせず、
            # 売上高成長率を「欠損として扱う」（= ? データ不足）。
            # ⚠ `= 0` に `要確認` を立てるかは正本に明記が無い。立てない側に倒す
            # （2026-09-11 の計画 docs/plans/2026-09-11-3b2-metrics.md Task 3 で決定）。
            if val == 0:
                return Missing(MissingKind.DATA_INSUFFICIENT, "前年Revenue(TTM)が0")
            if val < 0:
                return Missing(
                    MissingKind.DATA_INSUFFICIENT, "前年Revenue(TTM)が負", needs_review=True
                )
            return None
        case DenominatorRole.TOTAL_ASSETS:
            if val == 0:
                return Missing(MissingKind.NOT_APPLICABLE, "Total Assetsが0")
            if val < 0:
                return Missing(
                    MissingKind.DATA_INSUFFICIENT, "Total Assetsが負", needs_review=True
                )
            return None
        case DenominatorRole.AVERAGE_STOCKHOLDERS_EQUITY:
            # ROE算出対象外は3-3章で既定済み。= 0 も < 0 も同じ扱い（要確認は立てない）。
            if val <= 0:
                return Missing(
                    MissingKind.NOT_APPLICABLE, "平均株主資本が0以下（ROE算出対象外）"
                )
            return None
        case _:
            assert_never(role)


class CurrentLiabilitiesState(Enum):
    """Current Ratio の分母判定の7状態（正本 4-1-10-1章 982〜988行の表）。"""

    USABLE = "usable"  # 正の分母。通常計算へ
    PROVED_ZERO = "proved_zero"  # 所定条件を満たす0 → ZERO_DENOMINATOR
    UNPROVED_ZERO = "unproved_zero"  # 条件を満たさない0 → DATA_INSUFFICIENT + 要確認
    BOTH_ZERO = "both_zero"  # AssetsCurrentも0 → DATA_INSUFFICIENT + 要確認
    NEGATIVE = "negative"  # LiabilitiesCurrent < 0 → DATA_INSUFFICIENT + 要確認
    ASSETS_NEGATIVE = "assets_negative"  # AssetsCurrent < 0 → DATA_INSUFFICIENT + 要確認
    PERIOD_MISMATCH = "period_mismatch"  # 残高日付が揃わない → DATA_INSUFFICIENT + 要確認


def _satisfies_zero_liabilities_conditions(
    liabilities_current: BalanceValue, *, adopted_accn: str, quarter_end: date
) -> bool:
    """所定条件（正本 4-1-10-1章 968〜976行）のうち、値から検査できるものを判定する。

    ⚠ 条件そのものはここへ書き写さない（正本 978〜980行「他章では書き写さず参照する」）。
    実行可能な述語として1か所にまとめ、コメントは正本の節番号だけを指す。

    ⚠ 「標準 us-gaap の非 dimensional」（正本 973行の項目4）だけは、
    `BalanceValue` / `AdoptedFact` が dimension の情報を持たないためここでは
    検査できない。現状は取得経路が保証している
    （`src/scoring/point_in_time.py:138-139` — frames / companyconcept は
    非 dimensional の素の fact だけを返す。`SPECS["liabilities_current"].taxonomy`
    （`src/scoring/tag_selection.py`）は `us-gaap` 固定）。
    2026-09-11 に ynym が「取得経路の保証に依存し、型では保証しない」と裁定した。
    新しい取得経路を足すときは再判定する。
    """
    fact = liabilities_current.fact
    tag_matches = liabilities_current.adopted_tag == _ZERO_LIABILITIES_TAG
    value_is_zero = liabilities_current.val == 0
    end_matches = fact.end == quarter_end
    accn_matches = fact.accn == adopted_accn
    # 報告通貨単位の一致（正本 972行）: `SPECS` が定めた採用時の unit
    # （`tag_selection.SPECS["liabilities_current"].unit`）と照合する。
    unit_matches = fact.unit == SPECS["liabilities_current"].unit
    return (
        tag_matches and value_is_zero and end_matches and accn_matches and unit_matches
    )


def classify_current_liabilities(
    *,
    assets_current: BalanceValue,
    liabilities_current: BalanceValue,
    adopted_accn: str,  # 採用した submission。fact 自身の accn と比べる相手
    quarter_end: date,
) -> tuple[CurrentLiabilitiesState, Missing | None]:
    """Current Ratio の分母を判定する（正本 4-1-10-1章）。

    ⚠ Current Liabilities だけは基本規則（`check_denominator`）から外れる
    （正本 4-1-10章 941〜944行）。0を`算出対象外`にすると健全な企業を
    不当に下げるため、所定条件を満たす0だけを`分母0`として扱う。

    ⚠ タグ自体が無い（`Missing`）ケースはこの関数の入力型（`BalanceValue`）では
    表せない。呼び出し側（`compute_metrics`）が `Missing` のまま扱う
    （この関数を呼ばない。Task 9 の入口テストで固定する）。

    判定の順序を固定する（順序を変えると結果が変わる）:
    1. 残高日付の一致。揃わなければ `PERIOD_MISMATCH`
    2. `AssetsCurrent < 0` → `ASSETS_NEGATIVE`（正本 586〜587行。0分母の判定より先に置く。
       後ろに置くと、分母が正のとき負の Current Ratio を値として返してしまう）
    3. `LiabilitiesCurrent < 0` → `NEGATIVE`
    4. 両方 `0` → `BOTH_ZERO`（正本 987行。所定条件の判定より先に落とす）
    5. `LiabilitiesCurrent == 0` → 所定条件を満たせば `PROVED_ZERO`、満たさなければ
       `UNPROVED_ZERO`
    6. それ以外 → `USABLE`
    """
    if not (assets_current.end == liabilities_current.end == quarter_end):
        return CurrentLiabilitiesState.PERIOD_MISMATCH, Missing(
            MissingKind.DATA_INSUFFICIENT,
            "AssetsCurrentとLiabilitiesCurrentの残高日付が四半期末と揃わない",
            needs_review=True,
        )
    if assets_current.val < 0:
        return CurrentLiabilitiesState.ASSETS_NEGATIVE, Missing(
            MissingKind.DATA_INSUFFICIENT, "AssetsCurrentが負", needs_review=True
        )
    if liabilities_current.val < 0:
        return CurrentLiabilitiesState.NEGATIVE, Missing(
            MissingKind.DATA_INSUFFICIENT, "LiabilitiesCurrentが負", needs_review=True
        )
    if assets_current.val == 0 and liabilities_current.val == 0:
        return CurrentLiabilitiesState.BOTH_ZERO, Missing(
            MissingKind.DATA_INSUFFICIENT,
            "AssetsCurrentとLiabilitiesCurrentが両方0",
            needs_review=True,
        )
    if liabilities_current.val == 0:
        if _satisfies_zero_liabilities_conditions(
            liabilities_current, adopted_accn=adopted_accn, quarter_end=quarter_end
        ):
            # needs_review は立てない（PROVED_ZERO は「確認できた0」であり要確認ではない）
            return CurrentLiabilitiesState.PROVED_ZERO, Missing(
                MissingKind.ZERO_DENOMINATOR, "LiabilitiesCurrentが所定条件を満たして0"
            )
        return CurrentLiabilitiesState.UNPROVED_ZERO, Missing(
            MissingKind.DATA_INSUFFICIENT,
            "LiabilitiesCurrentが0だが所定条件を満たさない",
            needs_review=True,
        )
    return CurrentLiabilitiesState.USABLE, None
