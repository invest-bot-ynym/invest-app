"""軸スコアの合成（設計 3-2章・4-2/4-3/4-4章のウェイト）。

⚠ **3要素軸は3要素すべて必須。1要素でも真のデータ欠損なら軸全体を `? データ不足`**
（正本 3-2章）。

⚠ **欠損要素へ値を代入しない。** 軸内の50点代入は 2026-09-08 に廃止された。
⚠ **残存要素へウェイトを再配分しない。** 再配分すると、欠損した要素の評価を
残りの要素が肩代わりすることになり、欠けている事実が消える。

⚠ **合成式は `Σ 要素スコア × ウェイト`**（正本 3-2章。2026-09-16 に正本へ明記した）。
「ウェイト合計100%」「再配分しない」「3要素すべて必須」から一意に決まる。
⚠ **ここでは丸めない。** 丸めの位置は7-5章だけなので `Fraction` のまま次段へ渡す。
"""

from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction

from src.scoring.metric_score import MetricScore, MetricScoreStatus
from src.scoring.metric_spec import METRIC_SPECS, Axis

# 軸スコアを出せなくする状態（NOT_APPLICABLE は含めない。3-3章の既定0点として
# 計算に参加し、欠損に数えない）。DATA_INSUFFICIENT / NOT_ACQUIRED / OUT_OF_SCOPE の
# 3つは正本上「別状態」なので（4-7-3章）、AxisScore 側では単一集合へまとめず
# insufficient / not_acquired / out_of_scope の3タプルに分けて返す。


@dataclass(frozen=True)
class AxisScore:
    """軸1本の結果。

    `score` が None なら `? データ不足` ／ `model_out_of_scope`（画面側の見せ分けは
    呼び出し側の仕事。ここでは理由を3つに区別して返すところまでが責務）。
    ⚠ 丸めない（7-5章）。整数への四捨五入は最終スコアだけで、それは 3b-4 の担当。

    理由を1つのタプルへまとめず3つに分けているのは、`? データ不足` /
    `算出対象外` / `model_out_of_scope` が正本上**別状態**だから（4-7-3章）。
    まとめると次の2点が壊れる。

    - `insufficient`（真のデータ欠損）は 3-2章の「真のデータ欠損数」の実体になる。
      `out_of_scope`（profile 外）を混ぜると、数えてはいけないものを数えてしまう
      （3-2章「`scoring_profile` により構造上適用外の要素は…真のデータ欠損数にも
      数えない」、4-7-4章）
    - `not_acquired`（取得失敗）を混ぜると、`? データ不足` として画面に出てしまう。
      `values.NotAcquired` の docstring が明示的に禁止している
      （「`Missing` へ変換してはならない（`? データ不足` に見せない）」）

    3つのどれか1本でも非空なら `score` は None（軸スコアを出さないこと自体は
    従来どおり）。**スコア算出の停止と、欠損数の計上は別の話**という点が今回の主眼。
    この対応（非空↔None、すべて空↔非None）と 0〜100 の範囲は `__post_init__` が
    強制する。`compose_axis()` を通さず直接組み立てても崩せないようにするため。
    """

    axis: Axis
    score: Fraction | None
    insufficient: tuple[str, ...]
    not_acquired: tuple[str, ...]
    out_of_scope: tuple[str, ...]
    members: tuple[MetricScore, ...]

    def __post_init__(self) -> None:
        # 契約検査は raise で行う（`python -O` で消える assert は src/scoring/ 配下で
        # 禁止。下の compose_axis() 内の raise に倣う）
        blocked = self.insufficient + self.not_acquired + self.out_of_scope
        if blocked and self.score is not None:
            raise ValueError(
                f"{self.axis.value}: 欠損・取得失敗・対象外がある軸は"
                f"軸スコアを出さないこと"
                f"（受け取った score: {self.score} / 理由: {sorted(blocked)}）"
            )
        if not blocked and self.score is None:
            raise ValueError(
                f"{self.axis.value}: 欠損・取得失敗・対象外が1件も無いのに"
                "score が None です"
            )
        # ⚠ 範囲だけを見る。丸めない（7-5章）
        if self.score is not None and not 0 <= self.score <= 100:
            raise ValueError(
                f"{self.axis.value}: 軸スコアは0〜100に収まること"
                f"（受け取った score: {self.score}）"
            )


def compose_axis(scores: Sequence[MetricScore], *, axis: Axis) -> AxisScore:
    """軸を構成する3要素から軸スコアを作る。"""
    expected = {name for name, spec in METRIC_SPECS.items() if spec.axis is axis}
    if not expected:
        raise ValueError(
            f"{axis.value}: この軸の指標が登録されていないので軸スコアを作れない"
            "（バリュエーションと Technical の指標は 3c）"
        )
    if len(scores) != len(expected):
        raise ValueError(
            f"{axis.value}: 要素は{len(expected)}件そろえて渡すこと"
            f"（受け取った件数: {len(scores)}）"
        )
    got = {s.metric for s in scores}
    if got != expected:
        raise ValueError(
            f"{axis.value}: この軸に属さない指標が混ざっています"
            f"（期待: {sorted(expected)} / 受領: {sorted(got)}）"
        )

    insufficient = tuple(
        s.metric for s in scores if s.status is MetricScoreStatus.DATA_INSUFFICIENT
    )
    not_acquired = tuple(
        s.metric for s in scores if s.status is MetricScoreStatus.NOT_ACQUIRED
    )
    out_of_scope = tuple(
        s.metric for s in scores if s.status is MetricScoreStatus.OUT_OF_SCOPE
    )
    members = tuple(scores)
    if insufficient or not_acquired or out_of_scope:
        return AxisScore(
            axis=axis,
            score=None,
            insufficient=insufficient,
            not_acquired=not_acquired,
            out_of_scope=out_of_scope,
            members=members,
        )

    total = Fraction(0)
    for s in scores:
        # ここへ来る状態は SCORED か NOT_APPLICABLE だけで、どちらも score を持つ。
        # 契約検査は raise で行う（`python -O` で消える assert は src/scoring/ 配下で
        # 禁止。ytd_quarterize.py:82・record.py:121 に倣う）
        if s.score is None:
            raise ValueError(
                f"{s.metric}: status={s.status.value} なのに score が None です"
            )
        total += METRIC_SPECS[s.metric].weight * s.score
    return AxisScore(
        axis=axis,
        score=total,
        insufficient=(),
        not_acquired=(),
        out_of_scope=(),
        members=members,
    )
