"""指標1本の結果型（3b-2 Task 2）。

指標の結果は2種類ある。「比率が出る」場合（`MetricValue`）と、
「比率は出ないが状態が決まる」場合（`GrowthTransition`。成長率の非正値処理。
正本 4-2-1章）。後者を `Missing.detail` の文字列へ畳まない。
3b-3 が 5-3-2章の固定点へ変換するとき、状態を型で受け取れる必要がある。

このパッケージ（src/scoring/）は純粋ロジックだけを置く。
HTTP・DB・ファイルを import しない。
"""

from dataclasses import dataclass
from enum import Enum
from fractions import Fraction
from typing import Generic, TypeVar

from src.scoring.average_equity import AverageEquityValue
from src.scoring.fcf import FcfTtm
from src.scoring.normalize import FyValue
from src.scoring.provenance import BalanceValue, TtmValue, check_scale, check_val
from src.scoring.values import Available, Missing, NotAcquired

# 由来として運べる型の union。TtmValue / FyValue / BalanceValue（Task 2）に、
# AverageEquityValue（Task 7）、FcfTtm（Task 8。fcf_margin の分子）を追加した。
# ⚠ CommonEquityValue は今回も MetricInput に載せないため足していない。
#   後続タスクが要るときにここへ追加する。前倒しで足さない。
type Provenance = TtmValue | FyValue | BalanceValue | AverageEquityValue | FcfTtm

# ⚠ 共変で固定する（理由は Available の docstring）。
# PEP 695 の `class MetricInput[P: Provenance]:` でも型検査器は共変と推論するが、
# **推論だと将来の変更で黙って不変へ切り替わり、遠くの呼び出し側で初めて壊れる**。
# 明示しておくと、反変位置へ使うメソッドを足した時点で定義側が落ちる。
# 現に mypy は推論任せのままでも共変と判定していたが、Pyright は不変と判定していた
# （3b-2 の実装で `MetricInput[TtmValue]` を `MetricInput[Provenance]` 引数へ渡す
# 箇所が30件以上に増え、この食い違いが顕在化した）。
P_co = TypeVar("P_co", bound=Provenance, covariant=True)


@dataclass(frozen=True)
class MetricInput(Generic[P_co]):
    """指標の構成要素1つと、その由来。P で期間の型を縛る。

    ⚠ `val` / `scale` は `provenance` から写した値。`__post_init__` で
    一致を検証する（不一致は `ValueError`）。写した値と由来がずれると
    「指標を単独確認できる」という完了条件が壊れる。

    ⚠ **型変数は共変**（`MetricInput[TtmValue]` を `MetricInput[Provenance]` として
    渡せる）。`frozen=True` で `provenance`（および `val` / `scale`）は読み取り専用
    なので、共変にしても型として安全。

    ⚠ **`P_co` を反変位置で受け取るメソッドを足さないこと**
    （例: `def replaced(self, provenance: P_co) -> "MetricInput[P_co]"`）。足すと
    共変が不健全になる。明示的な共変 `TypeVar` にしてあるので、そのときは
    **この定義の場所で**型検査が落ちる（遠くの呼び出し側ではなく）。
    """

    role: str  # "numerator" / "denominator" / "current" / "prior" ...
    source: str  # SPECS のキー、または "fcf" / "average_stockholders_equity"
    val: int
    scale: int
    provenance: P_co

    def __post_init__(self) -> None:
        # ⚠ 一致の検証より先に、値そのものの妥当性を見る。
        # provenance 側と両方が同じように壊れていると一致検証は素通りするため
        check_val(self.val)
        check_scale(self.scale)
        if self.val != self.provenance.val:
            raise ValueError(
                f"val が provenance と食い違う: {self.val} != {self.provenance.val}"
            )
        if self.scale != self.provenance.scale:
            raise ValueError(
                f"scale が provenance と食い違う: {self.scale} != {self.provenance.scale}"
            )


@dataclass(frozen=True)
class MetricValue:
    """比率が出る指標1本の結果。

    ⚠ **`ratio` が `ratio_of(inputs[0], inputs[1])` と一致することは不変条件にしない**
    （2026-09-11 の pl 第2周で提案されたが棄却した）。この型は比率指標
    （`numerator / denominator`）だけでなく**成長率（`(当年 − 前年) / 前年` という
    別式）にも使う**ので、`ratio_of` と一致させる不変条件は成り立たない。
    ⚠ **`inputs` の件数も2に固定しない**（将来3要素以上の指標がありうる）。
    """

    metric: str
    ratio: Fraction
    inputs: tuple[MetricInput[Provenance], ...]

    def __post_init__(self) -> None:
        # 由来の無い指標値を作らせない（「単独確認できる」という完了条件のため）
        if not self.inputs:
            raise ValueError(f"{self.metric}: inputs が空の MetricValue は作れません")


class GrowthState(Enum):
    """成長率の状態（正本 4-2-1章の表 1560〜1570行）。

    ⚠ **この Enum は Task 6（metrics_growth.py）ではなくここに置く。**
    `GrowthTransition` が持つ値なので結果型の側に属するうえ、
    `metrics_growth.py` が `MetricInput` をここから import する以上、
    向こうに置くと循環 import になる（2026-09-11 修正）。
    """

    NORMAL = "normal"  # 表1行目: 前年 > 0, 当年 > 0（比率が出る。通常経路）
    PROFIT_TO_LOSS = "profit_to_loss"  # 表2行目: 前年 > 0, 当年 ≤ 0
    LOSS_TO_PROFIT = "loss_to_profit"  # 表3行目: 前年 < 0, 当年 > 0
    LOSS_TO_BREAKEVEN = "loss_to_breakeven"  # 表4行目: 前年 < 0, 当年 = 0
    LOSS_NARROWED = "loss_narrowed"  # 表5a行目: 前年 < 0, 当年 < 0, |当年| < |前年|
    LOSS_FLAT_OR_WIDENED = "loss_flat_or_widened"  # 表5b行目: |当年| ≥ |前年|
    ZERO_TO_PROFIT = "zero_to_profit"  # 表6行目: 前年 = 0, 当年 > 0
    ZERO_TO_NONPOSITIVE = "zero_to_nonpositive"  # 表7行目: 前年 = 0, 当年 ≤ 0


@dataclass(frozen=True)
class GrowthTransition:
    """比率が出ない成長の状態（正本 4-2-1章の表 2〜7行）。

    ⚠ `Missing.detail` の文字列へ畳むための型ではない。
    3b-3 が 5-3-2章の固定点へ変換するとき、状態を型として受け取る必要があるため、
    独立した型として持つ。
    """

    metric: str
    state: GrowthState
    inputs: tuple[MetricInput[Provenance], ...]

    def __post_init__(self) -> None:
        # NORMAL は比率が出る経路（MetricValue）なので、この型に入ってはいけない
        if self.state is GrowthState.NORMAL:
            raise ValueError(
                f"{self.metric}: NORMAL は MetricValue の経路です"
                "（GrowthTransition に入れないこと）"
            )
        # 前年と当年の2件。両期の由来を保持する契約
        if len(self.inputs) != 2:
            raise ValueError(
                f"{self.metric}: GrowthTransition の inputs は前年・当年の2件です"
                f"（受け取った件数: {len(self.inputs)}）"
            )


type MetricOutcome = Available[MetricValue | GrowthTransition] | Missing | NotAcquired


def ratio_of(
    numerator: MetricInput[Provenance], denominator: MetricInput[Provenance]
) -> Fraction:
    """実額どうしの比を厳密分数で返す（実額 = val / scale）。

    ⚠ 分母が0のときは例外にする（ZeroDivisionError）。0 と負値の扱いは
    `denominator.py`（Task 3）が呼び出し前に判定する規則（正本 4-1-10章）なので、
    ここへ0が来たら実装の誤り。
    """
    num = Fraction(numerator.val, numerator.scale)
    den = Fraction(denominator.val, denominator.scale)
    if den == 0:
        raise ZeroDivisionError("分母が0の MetricInput が ratio_of へ渡された")
    return num / den
