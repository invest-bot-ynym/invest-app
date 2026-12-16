"""軸の束から Base Score を作る（設計 3-1章・7-1-2章・7章冒頭）。

Radar Score（3軸）と Rotation / Multibagger Base Score（5軸）で共通する部分:

- **線形加重和**（7章冒頭「5軸の合成方式は線形加重和を維持する」）
- **必要な軸が1つでも欠けたら計算しない**（3-1章・7-1-2章）
- ⚠ **欠損軸へ値を代入しない。残る軸へウェイトを再配分しない**（3-1章）

⚠ 丸めない（7-5章）。0〜100 への丸め込みと整数化は呼び出し側の仕事。
"""

from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction

from src.scoring.axis_score import AxisScore
from src.scoring.metric_spec import Axis
from src.scoring.strategy_spec import (
    AXIS_WEIGHTS,
    ScoreKind,
    ScoreStatus,
    required_axes,
)

_AXIS_FLOOR = Fraction(0)
_AXIS_CEILING = Fraction(100)


@dataclass(frozen=True)
class BaseScore:
    """Risk 減点を当てる前のスコア。

    ⚠ `value` は丸めない（7-5章）。
    ⚠ 欠損の理由は3つに分けて持つ（`AxisScore` と同じ理由。3-2章・4-7-3章）。
    """

    score_kind: ScoreKind
    status: ScoreStatus
    value: Fraction | None
    insufficient_axes: tuple[Axis, ...]
    not_acquired_axes: tuple[Axis, ...]
    out_of_scope_axes: tuple[Axis, ...]

    def __post_init__(self) -> None:
        # `compose_base_score` を通さずに直接組み立てられるので、status と
        # 他フィールドの食い違いをここで止める（通過判定を黙って狂わせるため）。
        reason_axes = {
            ScoreStatus.DATA_INSUFFICIENT: self.insufficient_axes,
            ScoreStatus.NOT_ACQUIRED: self.not_acquired_axes,
            ScoreStatus.MODEL_OUT_OF_SCOPE: self.out_of_scope_axes,
        }
        if self.status is ScoreStatus.SCORED:
            if self.value is None:
                raise ValueError(f"{self.status.value}なのに value が無い")
            listed = [a.value for axes in reason_axes.values() for a in axes]
            if listed:
                raise ValueError(
                    f"{self.status.value}なのに欠損軸が残っている: {sorted(listed)}"
                )
            # 出力側の範囲はここで守る。入力側（軸スコアが0〜100か）は
            # `AxisScore.__post_init__` が守るので `compose_base_score` では見ない。
            if not (_AXIS_FLOOR <= self.value <= _AXIS_CEILING):
                raise ValueError(
                    f"Base Score は0〜100の範囲（受け取った値: {self.value}）"
                )
            return

        if self.value is not None:
            raise ValueError(
                f"{self.status.value}なのに value がある（受け取った値: {self.value}）"
            )
        # ⚠ status は out_of_scope > not_acquired > insufficient の優先順位で
        # 決まる（`compose_base_score`）。対応するタプル以外が空とは限らない。
        if not reason_axes[self.status]:
            raise ValueError(f"{self.status.value}なのに該当する欠損軸が無い")


def compose_base_score(
    axes: Sequence[AxisScore], *, score_kind: ScoreKind
) -> BaseScore:
    """そのスコアが必要とする軸を全件そろえて渡すこと。"""
    expected = required_axes(score_kind)
    got = [a.axis for a in axes]
    if len(got) != len(set(got)):
        raise ValueError(f"軸が重複している: {[a.value for a in got]}")
    if set(got) != expected:
        raise ValueError(
            f"{score_kind.value}: 軸は{len(expected)}本そろえて渡すこと"
            f"（期待: {sorted(a.value for a in expected)} / "
            f"受け取った: {sorted(a.value for a in got)}）"
        )

    insufficient: list[Axis] = []
    not_acquired: list[Axis] = []
    out_of_scope: list[Axis] = []
    for axis_score in axes:
        if axis_score.out_of_scope:
            out_of_scope.append(axis_score.axis)
        elif axis_score.not_acquired:
            not_acquired.append(axis_score.axis)
        elif axis_score.insufficient or axis_score.score is None:
            insufficient.append(axis_score.axis)

    # 4-7-3章: profile が合わなければ**モデル全体**が model_out_of_scope。
    # 軸の一部だけが構成外になることは現行の profile 構成では起きない（3-2章）。
    if out_of_scope and len(out_of_scope) != len(expected):
        raise ValueError(
            "model_out_of_scope はモデル全体で起きる（4-7-3章）。"
            f"一部の軸だけが構成外になっている: {[a.value for a in out_of_scope]}"
        )

    if out_of_scope:
        status = ScoreStatus.MODEL_OUT_OF_SCOPE
    elif not_acquired:
        status = ScoreStatus.NOT_ACQUIRED
    elif insufficient:
        status = ScoreStatus.DATA_INSUFFICIENT
    else:
        status = ScoreStatus.SCORED

    if status is not ScoreStatus.SCORED:
        return BaseScore(
            score_kind=score_kind,
            status=status,
            value=None,
            insufficient_axes=tuple(insufficient),
            not_acquired_axes=tuple(not_acquired),
            out_of_scope_axes=tuple(out_of_scope),
        )

    weights = AXIS_WEIGHTS[score_kind]
    total = Fraction(0)
    for axis_score in axes:
        score = axis_score.score
        if score is None:  # pragma: no cover - 上の分岐で除外済み
            raise ValueError(f"{axis_score.axis.value}: 軸スコアが無い")
        # ⚠ 軸スコアが0〜100かはここで見ない。`AxisScore.__post_init__` が
        # 構築時に守るので、ここへ範囲外の値は届かない（2026-09-16 に一本化）。
        total += score * weights[axis_score.axis]

    return BaseScore(
        score_kind=score_kind,
        status=status,
        value=total,
        insufficient_axes=(),
        not_acquired_axes=(),
        out_of_scope_axes=(),
    )
