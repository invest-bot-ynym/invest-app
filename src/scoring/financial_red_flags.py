"""財務 Red Flag の判定（設計 6-3章・6-3-1章・6-3-2章）。

⚠ **このモジュールは判定するだけで、減点しない。**
合算と上限 −30 は `risk.py`（6-1章）、最終スコアへの適用は
`strategy_score.py`（7-4章）。

⚠ **入力はすべて引数で受け取る。** `src/scoring/` は DB も HTTP も触らない。
`Total Assets` の遅延取得（条件Bに入った銘柄だけ。6-3-2章）は呼び出し側の制御で、
ここは「渡されなければ `判定不能`」とするだけ。

⚠ **還元可能でない TTM を使う Red Flag は `判定不能`**（6-3-1章・10-9-1章）。
⚠ **`判定不能` を `不成立` と混ぜない**（3-1章）。数値上はどちらも減点0だが、
「データが無いだけ」と「健全と確認できた」は別の状態である。
"""

from dataclasses import dataclass
from datetime import date
from fractions import Fraction

from src.scoring.common_equity import CommonEquityValue
from src.scoring.fcf import FcfTtm
from src.scoring.metric_spec import GENERAL_COMPANY
from src.scoring.metric_value import MetricOutcome, MetricValue
from src.scoring.metrics_soundness import CURRENT_RATIO
from src.scoring.provenance import BalanceValue, TtmValue
from src.scoring.red_flags import RedFlagAssessment, RedFlagKind, RedFlagOutcome
from src.scoring.reducible import is_reducible_fcf, is_reducible_ttm
from src.scoring.tag_selection import SPECS
from src.scoring.values import Available, Datum

# 4-7章。この profile の企業だけが財務 Red Flag の対象になる。
# ⚠ 定義は metric_spec.py が正本。ここへ写すと、profile 名を変えたときに
# 片方だけ古くなる。


@dataclass(frozen=True)
class FinancialRedFlagInputs:
    """財務 Red Flag 5種の判定に要る入力（設計 6-3章）。

    ⚠ `total_assets` は条件B（FCF ≤ 0）に入った銘柄だけ遅延取得する
    （6-3-2章）。取得していなければ `Missing` を渡すこと。
    """

    common_equity: Datum[CommonEquityValue]
    net_income_ttm: Datum[TtmValue]
    net_income_ttm_prior: Datum[TtmValue]
    fcf_ttm: Datum[FcfTtm]
    fcf_ttm_prior: Datum[FcfTtm]
    current_ratio: MetricOutcome
    long_term_debt: Datum[BalanceValue]
    total_assets: Datum[BalanceValue]


# 期待する指標名・タグ。⚠ 定義は他モジュールが正本なので、ここへ写さず引く。
# 3b-5 で接続するとき、別の指標や別タグの値を誤って渡しても型検査では
# 気づけないので、使う前に照合する。
_NET_INCOME_TAGS = frozenset(SPECS["net_income"].tag_priority)
_LONG_TERM_DEBT_TAGS = frozenset(SPECS["long_term_debt"].tag_priority)
_TOTAL_ASSETS_TAGS = frozenset(SPECS["total_assets"].tag_priority)


def _amount(val: int, scale: int) -> Fraction:
    """scale 倍整数を実額へ戻す。"""
    return Fraction(val, scale)


def _usable_ttm(datum: Datum[TtmValue]) -> TtmValue | None:
    """Red Flag の判定に使える TTM なら返す。使えなければ None。"""
    if not isinstance(datum, Available):
        return None
    if not is_reducible_ttm(datum.value):
        return None
    return datum.value


def _usable_fcf(datum: Datum[FcfTtm]) -> FcfTtm | None:
    if not isinstance(datum, Available):
        return None
    if not is_reducible_fcf(datum.value):
        return None
    return datum.value


def _is_prior(prior_end: date, current_end: date) -> bool:
    """前年TTM が直近TTM より古いか。

    ⚠ 厳密に「1年前」かは見ない（それは 4-1章の期間検査の領分）。
    ここで防ぎたいのは、直近と前年を**逆に渡す**取り違えと、
    同じ TTM を2回渡す取り違え。型が同じなので型検査では防げない。
    """
    return prior_end < current_end


def _require_tag(actual: str, expected: frozenset[str], *, role: str) -> None:
    """採用タグが期待どおりかを確かめる。

    ⚠ 不一致は「データが無い」ではなく**配線の誤り**なので判定不能にしない。
    判定不能へ倒すと、3b-5 の接続ミスが「データ不足の銘柄が多い」という形に
    紛れて気づけなくなる。
    """
    if actual not in expected:
        raise ValueError(
            f"{role} に別のタグの値が渡されている"
            f"（期待: {sorted(expected)} / 受け取った: {actual}）"
        )


def _decide(kind: RedFlagKind, triggered: bool) -> RedFlagAssessment:
    return RedFlagAssessment(
        kind=kind,
        outcome=(
            RedFlagOutcome.TRIGGERED if triggered else RedFlagOutcome.NOT_TRIGGERED
        ),
    )


def _undetermined(kind: RedFlagKind, *, needs_review: bool = False) -> RedFlagAssessment:
    return RedFlagAssessment(
        kind=kind, outcome=RedFlagOutcome.UNDETERMINED, needs_review=needs_review
    )


def _assess_common_equity(datum: Datum[CommonEquityValue]) -> RedFlagAssessment:
    """普通株主資本が0以下（重度 −20）。

    ⚠ 残高項目なので還元可能性の検査は要らない（6-3-1章）。
    """
    kind = RedFlagKind.COMMON_EQUITY_NEGATIVE
    if not isinstance(datum, Available):
        return _undetermined(kind)
    value = datum.value
    return _decide(kind, _amount(value.val, value.scale) <= 0)


def _assess_profit_to_loss(
    current: Datum[TtmValue], prior: Datum[TtmValue]
) -> RedFlagAssessment:
    """黒字TTM→赤字TTM（中度 −10）。

    ⚠ 単なる利益減少では発動しない。前年 > 0 かつ 直近 ≤ 0 の両方が要る。
    """
    kind = RedFlagKind.PROFIT_TO_LOSS
    current_ttm = _usable_ttm(current)
    prior_ttm = _usable_ttm(prior)
    if current_ttm is None or prior_ttm is None:
        return _undetermined(kind)
    _require_tag(current_ttm.adopted_tag, _NET_INCOME_TAGS, role="直近の純利益TTM")
    _require_tag(prior_ttm.adopted_tag, _NET_INCOME_TAGS, role="前年の純利益TTM")
    if not _is_prior(prior_ttm.quarters[-1].end, current_ttm.quarters[-1].end):
        return _undetermined(kind)
    prior_amount = _amount(prior_ttm.val, prior_ttm.scale)
    current_amount = _amount(current_ttm.val, current_ttm.scale)
    return _decide(kind, prior_amount > 0 and current_amount <= 0)


def _assess_fcf_streak(
    current: Datum[FcfTtm], prior: Datum[FcfTtm]
) -> RedFlagAssessment:
    """FCF赤字継続（中度 −10）。

    ⚠ 直近だけマイナスでは発動しない。
    """
    kind = RedFlagKind.FCF_NEGATIVE_STREAK
    current_fcf = _usable_fcf(current)
    prior_fcf = _usable_fcf(prior)
    if current_fcf is None or prior_fcf is None:
        return _undetermined(kind)
    if not _is_prior(prior_fcf.quarters[-1].end, current_fcf.quarters[-1].end):
        return _undetermined(kind)
    current_amount = _amount(current_fcf.val, current_fcf.scale)
    prior_amount = _amount(prior_fcf.val, prior_fcf.scale)
    return _decide(kind, current_amount < 0 and prior_amount < 0)


def _assess_liquidity_and_burn(
    current_ratio: MetricOutcome, fcf: Datum[FcfTtm]
) -> RedFlagAssessment:
    """短期支払力不足＋Cash Burn（中度 −10）。

    ⚠ 6-3-1章「Current Ratio が報告値でも、FCF の TTM が組めなければ判定不能」。
    ⚠ 1.0倍 は「発動の上限未満条件」なので、ちょうど 1.0 では発動しない。
    """
    kind = RedFlagKind.LIQUIDITY_AND_BURN
    fcf_ttm = _usable_fcf(fcf)
    if fcf_ttm is None:
        return _undetermined(kind)
    if not isinstance(current_ratio, Available):
        return _undetermined(kind)
    value = current_ratio.value
    if not isinstance(value, MetricValue):
        return _undetermined(kind)
    if value.metric != CURRENT_RATIO:
        raise ValueError(
            "Current Ratio に別の指標が渡されている"
            f"（期待: {CURRENT_RATIO} / 受け取った: {value.metric}）"
        )
    fcf_amount = _amount(fcf_ttm.val, fcf_ttm.scale)
    return _decide(kind, value.ratio < Fraction(1) and fcf_amount < 0)


# 6-3-2章の発動下限。設計の表そのまま。変更するときは必ず正本を先に直す。
# ⚠ 閾値は正式採用保留中で、初版では減点に使わない（risk.py の SUPPRESSED_KINDS）。
# 判定・記録はここで行う（範囲書4章「取得・計算・記録・再検証用出力まで」）。
_DEBT_YEARS_THRESHOLD = Fraction(7)
_DEBT_ASSET_RATIO_THRESHOLD = Fraction(1, 2)


def _assess_long_term_debt(
    long_term_debt: Datum[BalanceValue],
    total_assets: Datum[BalanceValue],
    fcf: Datum[FcfTtm],
) -> RedFlagAssessment:
    """長期負債負担（中度 −10・⚠ 初版では発動させない。6-3-2章）。

    ⚠ 条件AとBは FCF の符号で**排他に**選ぶ。両方を評価して重い方を採らない。
    ⚠ FCF が0以下であることだけを理由に発動しない（それは「FCF赤字継続」が見ている）。
    """
    kind = RedFlagKind.LONG_TERM_DEBT_BURDEN
    if not isinstance(long_term_debt, Available):
        return _undetermined(kind)
    debt = long_term_debt.value
    _require_tag(debt.adopted_tag, _LONG_TERM_DEBT_TAGS, role="長期負債")
    debt_amount = _amount(debt.val, debt.scale)

    # 境界表（6-3-2章）。⚠ FCF を見る前に決まる。
    if debt_amount < 0:
        return _undetermined(kind, needs_review=True)
    if debt_amount == 0:
        return _decide(kind, False)

    fcf_ttm = _usable_fcf(fcf)
    if fcf_ttm is None:
        return _undetermined(kind)

    # 範囲書2章: 長期負債は TTM.end と同日（許容差0日）で取得する。
    # ⚠ 条件A・B の両方に掛ける。片方だけに置くと、もう片方で別の基準日の
    # 残高と比べてしまう（条件B の assets.end 照合を足したとき、条件A の
    # FCF との照合を洗い忘れて実際に穴が残った）。
    if debt.end != fcf_ttm.quarters[-1].end:
        return _undetermined(kind)

    fcf_amount = _amount(fcf_ttm.val, fcf_ttm.scale)

    if fcf_amount > 0:
        # 条件A: 現在の FCF で返済すると仮定した負担年数
        return _decide(kind, debt_amount / fcf_amount >= _DEBT_YEARS_THRESHOLD)

    # 条件B: 総資産に対する長期負債負担
    if not isinstance(total_assets, Available):
        return _undetermined(kind)
    assets = total_assets.value
    _require_tag(assets.adopted_tag, _TOTAL_ASSETS_TAGS, role="総資産")
    # 4-1-11章: 分子と分母の四半期末をそろえる
    if assets.end != debt.end:
        return _undetermined(kind)
    assets_amount = _amount(assets.val, assets.scale)
    if assets_amount <= 0:
        return _undetermined(kind)
    return _decide(kind, debt_amount / assets_amount >= _DEBT_ASSET_RATIO_THRESHOLD)


def assess_financial_red_flags(
    inputs: FinancialRedFlagInputs, *, scoring_profile: str
) -> tuple[RedFlagAssessment, ...]:
    """財務 Red Flag 5種を判定する。**必ず5件返す。**

    ⚠ `financial_specialized` ではこの関数を呼ばない（監督裁定1）。
    profile が合わなければモデル全体が `model_out_of_scope` になり（4-7-3章）、
    戦略スコア自体が出ないので、Red Flag を評価する場面が無い。
    """
    if scoring_profile != GENERAL_COMPANY:
        raise ValueError(
            f"財務 Red Flag は {GENERAL_COMPANY} だけが対象（6-3-2章・4-7-3章）。"
            f"受け取った profile: {scoring_profile}"
        )
    return (
        _assess_common_equity(inputs.common_equity),
        _assess_profit_to_loss(inputs.net_income_ttm, inputs.net_income_ttm_prior),
        _assess_fcf_streak(inputs.fcf_ttm, inputs.fcf_ttm_prior),
        _assess_liquidity_and_burn(inputs.current_ratio, inputs.fcf_ttm),
        _assess_long_term_debt(
            inputs.long_term_debt, inputs.total_assets, inputs.fcf_ttm
        ),
    )
