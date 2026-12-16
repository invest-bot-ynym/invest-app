"""1指標1銘柄の 0〜100 変換(設計5章の処理順0〜6)。

⚠ **処理順そのものが正本の規定である**(5章 `:1967-1968`)。
曖昧にすると `算出対象外` の0点が「生値の0」として順位付けされ直す。

相対評価は母集団全体が揃わないと決まらないので2段階に分ける。
`prepare_metric` が手順0〜5-B を行い、`finalize_metric` が手順6の合成を行う。
"""

from dataclasses import dataclass, replace
from enum import Enum
from fractions import Fraction

from src.scoring.anchors import ANCHORS, absolute_score, clamp_for_ranking
from src.scoring.growth_points import growth_fixed_point
from src.scoring.metric_spec import METRIC_SPECS
from src.scoring.metric_value import GrowthTransition, MetricOutcome, MetricValue
from src.scoring.values import Datum, Missing, MissingKind, NotAcquired

# 5-1章: 絶対評価50% ＋ 相対評価50%(2026-08-25 に最終固定)。
# ⚠ 絶対評価が両端へ寄ることを理由にこの比率を変えない。判断は合成後の分布で行う
ABSOLUTE_WEIGHT = Fraction(1, 2)
RELATIVE_WEIGHT = Fraction(1, 2)


class MetricScoreStatus(Enum):
    """指標1本の結果状態。

    ⚠ `? データ不足` / `算出対象外` / `model_out_of_scope` は3つとも別状態である
    (正本 4-7-3章)。順に「値が無い」「値はあるが比率が成立しない」
    「値も比率もあるが式が業種に合わない」。画面では区別できる形で出す。
    """

    SCORED = "scored"
    OUT_OF_SCOPE = "model_out_of_scope"
    NOT_APPLICABLE = "not_applicable"
    DATA_INSUFFICIENT = "data_insufficient"
    NOT_ACQUIRED = "not_acquired"


@dataclass(frozen=True)
class MetricScore:
    """指標1本の 0〜100 結果。

    `in_population` が True のものだけが相対評価の母集団に入る。
    そのとき `ranking_input` に Clamp 済みの生値が入り、`score` は
    `finalize_metric` を通すまで None のままになる。

    `needs_review` は `values.Missing.needs_review`（`kind` と独立な「要確認一覧へ
    出す」印。values.py:63-66）を写したもの。`Missing` はここで `MetricScore` へ
    変換されて消えるが、`AxisScore.members` が保持するのは `MetricScore` だけなので、
    ここで写しておかないと denominator.py・common_equity.py が立てた印（タグ取り違え・
    符号誤りの疑いなど）が下流で失われ、要確認一覧を作れなくなる。
    """

    metric: str
    status: MetricScoreStatus
    score: Fraction | None
    in_population: bool
    ranking_input: Fraction | None
    detail: str = ""
    needs_review: bool = False

    def __post_init__(self) -> None:
        """prepare 相と finalize 相の**両方で**成り立つ条件だけを検査する。

        ⚠ **`in_population` が True なら `score` は非 None、は検査できない。**
        `prepare_metric` を抜けた直後は `score=None` のまま母集団に入っており、
        `finalize_metric` が percentile と合成して初めて埋まる。この2相は
        どちらも正当な状態なので、ここで縛ると prepare 相が構築できなくなる。
        `in_population` と `score` の対応は `finalize_metric` が受け持つ。

        ⚠ **`status` が SCORED でなければ `score` は None、も検査できない。**
        `NOT_APPLICABLE` だけは固定 0 点を持つ（手順3。正本 4-7-3章）。
        検査するのは「0点にしてはいけない3状態」に限る。

        契約検査は raise で行う（`python -O` で消える assert は使わない。
        src/scoring/ 配下の禁止規定）。
        """
        # 母集団に入るなら、相対評価へ渡す値が要る（finalize が必ず使う）
        if self.in_population and self.ranking_input is None:
            raise ValueError(
                f"{self.metric}: 母集団に入るのに ranking_input が無い"
            )
        # 逆向き。母集団に入らないのに順位付けの値を持たせない
        # （持たせると「入れ忘れ」と見分けが付かなくなる）
        if not self.in_population and self.ranking_input is not None:
            raise ValueError(
                f"{self.metric}: 母集団に入らないのに ranking_input がある"
            )
        # 母集団に入るのは通常の生値の経路だけ。固定点・データ不足は入らない
        if self.in_population and self.status is not MetricScoreStatus.SCORED:
            raise ValueError(
                f"{self.metric}: 母集団に入るのに status が "
                f"{self.status.value}（SCORED のはず）"
            )
        # ⚠ **この3状態を 0 点にしない**（正本 4-7-3章。0点は「悪い」を意味し、
        # 「値が無い」「取れなかった」「式の対象外」とは別物）。
        # _prepare_missing 手順4 のコメントで守っていた約束を型へ畳む
        if (
            self.status
            in (
                MetricScoreStatus.OUT_OF_SCOPE,
                MetricScoreStatus.NOT_ACQUIRED,
                MetricScoreStatus.DATA_INSUFFICIENT,
            )
            and self.score is not None
        ):
            raise ValueError(
                f"{self.metric}: {self.status.value} に score={self.score} が"
                "付いている（この3状態は 0 点にも何点にもしない）"
            )


def prepare_metric(
    outcome: MetricOutcome, *, metric: str, scoring_profile: str
) -> MetricScore:
    """手順0〜5-B。母集団に入るかと、相対へ渡す値を決める。"""
    spec = METRIC_SPECS[metric]

    # 手順0: profile 外はここで終了。スコアを出さず、母集団にも入れない
    # (0点にも50点にもしない。正本 4-7-4章)
    if scoring_profile not in spec.applicable_profiles:
        return MetricScore(
            metric=metric,
            status=MetricScoreStatus.OUT_OF_SCOPE,
            score=None,
            in_population=False,
            ranking_input=None,
            detail=f"scoring_profile={scoring_profile}",
        )

    # 取得失敗は `? データ不足` へ変換しない(values.py の NotAcquired 契約)
    if isinstance(outcome, NotAcquired):
        return MetricScore(
            metric=metric,
            status=MetricScoreStatus.NOT_ACQUIRED,
            score=None,
            in_population=False,
            ranking_input=None,
            detail=outcome.detail,
        )

    if isinstance(outcome, Missing):
        return _prepare_missing(outcome, metric=metric)

    value = outcome.value
    # 手順5: 比率が出ない成長の状態は固定点で終了。⚠ 相対評価と合成しない
    if isinstance(value, GrowthTransition):
        # 「値」と「どの指標か」の食い違い検出。契約検査は raise で行う
        # （`python -O` で消える assert は使わない。src/scoring/ 配下の禁止規定。
        # ytd_quarterize.py:82 に倣う）
        if value.metric != metric:
            raise ValueError(
                f"metric の食い違い: 期待={metric!r} 実際={value.metric!r}"
                "（GrowthTransition の中身が別の指標のものです）"
            )
        return MetricScore(
            metric=metric,
            status=MetricScoreStatus.SCORED,
            score=growth_fixed_point(value.state),
            in_population=False,
            ranking_input=None,
            detail=value.state.value,
        )

    # 手順6: 通常の生値。絶対評価と相対評価の両方へ掛ける
    # 契約検査は raise で行う（`python -O` で消える assert は使わない。src/scoring/
    # 配下の禁止規定。ytd_quarterize.py:82 に倣う）
    if not isinstance(value, MetricValue):
        raise ValueError(
            f"{metric}: GrowthTransition 分岐を抜けた後は MetricValue のはずが"
            f" {type(value)!r} だった"
        )
    # 「値」と「どの指標か」の食い違い検出（GrowthTransition と同じ契約）
    if value.metric != metric:
        raise ValueError(
            f"metric の食い違い: 期待={metric!r} 実際={value.metric!r}"
            "（MetricValue の中身が別の指標のものです）"
        )
    return MetricScore(
        metric=metric,
        status=MetricScoreStatus.SCORED,
        score=None,
        in_population=True,
        ranking_input=clamp_for_ranking(metric, value.ratio),
    )


def _prepare_missing(outcome: Missing, *, metric: str) -> MetricScore:
    """手順5-B・3・4。`Missing.kind` を何にするかの判定（手順2）は呼び出し側の仕事。"""
    # 手順5-B: 分母0 は絶対100点。⚠ ここで終わらない。
    # 相対には Clamp 上端の値を渡して母集団に入れる(絶対だけ100点にして
    # 相対を飛ばすと、この銘柄だけ 5-1章の 50/50 が崩れる)
    if outcome.kind is MissingKind.ZERO_DENOMINATOR:
        _, high = ANCHORS[metric]
        return MetricScore(
            metric=metric,
            status=MetricScoreStatus.SCORED,
            score=None,
            in_population=True,
            ranking_input=high,
            detail=outcome.detail,
            needs_review=outcome.needs_review,
        )

    # 手順3: 算出対象外は固定0点でここで終了。絶対も相対も通さず母集団にも入れない
    if outcome.kind is MissingKind.NOT_APPLICABLE:
        return MetricScore(
            metric=metric,
            status=MetricScoreStatus.NOT_APPLICABLE,
            score=Fraction(0),
            in_population=False,
            ranking_input=None,
            detail=outcome.detail,
            needs_review=outcome.needs_review,
        )

    # 手順4: `? データ不足`(比較条件変更・判定不能も同じ)。⚠ 0点にしない
    # values.py:77 の対応表に合わせて明示的に列挙する（catch-all にしない）。
    # 新しい MissingKind を足したときに黙って DATA_INSUFFICIENT へ落とさないため
    if outcome.kind in (
        MissingKind.DATA_INSUFFICIENT,
        MissingKind.COMPARISON_BASIS_CHANGED,
        MissingKind.UNDETERMINABLE,
    ):
        return MetricScore(
            metric=metric,
            status=MetricScoreStatus.DATA_INSUFFICIENT,
            score=None,
            in_population=False,
            ranking_input=None,
            detail=outcome.detail,
            needs_review=outcome.needs_review,
        )

    raise ValueError(f"未対応の MissingKind: {outcome.kind!r}")


def prepare_price_metric(
    datum: Datum[Fraction], *, metric: str, scoring_profile: str, detail: str = ""
) -> MetricScore:
    """株価由来の指標（3c-5 F2）の手順0〜5-B。

    `prepare_metric` の財務向け分岐（手順0・NotAcquired・Missing）と同じ判定を、
    `Datum[Fraction]`（3c-5 の原値は `GrowthTransition` を持たない）に絞って行う。
    `Missing` の分岐は `_prepare_missing` をそのまま再利用する。
    """
    spec = METRIC_SPECS[metric]

    # 手順0: profile 外はここで終了(0点にも50点にもしない。正本 4-7-4章)
    if scoring_profile not in spec.applicable_profiles:
        return MetricScore(
            metric=metric,
            status=MetricScoreStatus.OUT_OF_SCOPE,
            score=None,
            in_population=False,
            ranking_input=None,
            detail=f"scoring_profile={scoring_profile}",
        )

    # 取得失敗は `? データ不足` へ変換しない(values.py の NotAcquired 契約)
    if isinstance(datum, NotAcquired):
        return MetricScore(
            metric=metric,
            status=MetricScoreStatus.NOT_ACQUIRED,
            score=None,
            in_population=False,
            ranking_input=None,
            detail=datum.detail,
        )

    if isinstance(datum, Missing):
        return _prepare_missing(datum, metric=metric)

    # 通常の生値。絶対評価と相対評価の両方へ掛ける
    return MetricScore(
        metric=metric,
        status=MetricScoreStatus.SCORED,
        score=None,
        in_population=True,
        ranking_input=clamp_for_ranking(metric, datum.value),
        detail=detail,
    )


def finalize_metric(
    prepared: MetricScore, *, percentile: Fraction | None
) -> MetricScore:
    """手順6。絶対50% ＋ 相対50% で合成する(設計 5-1章)。⚠ 丸めない。"""
    if not prepared.in_population:
        if percentile is not None:
            raise ValueError(
                f"{prepared.metric}: 母集団に入らない指標へ percentile が渡された"
            )
        return prepared
    if percentile is None:
        raise ValueError(
            f"{prepared.metric}: 母集団に入る指標へ percentile が渡されていない"
        )

    # 契約検査は raise で行う（`python -O` で消える assert は使わない。src/scoring/
    # 配下の禁止規定。ytd_quarterize.py:82 に倣う）
    if prepared.ranking_input is None:
        raise ValueError(
            f"{prepared.metric}: 母集団に入る指標には ranking_input が必須です"
        )
    absolute = absolute_score(prepared.metric, prepared.ranking_input)
    combined = absolute * ABSOLUTE_WEIGHT + percentile * RELATIVE_WEIGHT
    return replace(prepared, score=combined)
