"""共通の受け渡し形式（3b-0）。

3b の全段階が「値あり」「値なし」「取得失敗」をこの3型で受け渡す
（docs/specs/2026-08-30-3b-implementation-scope.md・
docs/specs/2026-09-01-3b0-datum-contract-design.md）。
値なしの種類は設計書の状態に対応する。`算出対象外`（NOT_APPLICABLE）と
`分母0`（ZERO_DENOMINATOR）は指標計算（3b-2）で初めて現れる状態なので、ここで追加した
（docs/plans/2026-09-11-3b2-metrics.md Task 1）。

このパッケージ（src/scoring/）は純粋ロジックだけを置く。
HTTP・DB・ファイルを import しない。
"""

from dataclasses import dataclass
from enum import Enum
from typing import Generic, TypeVar

# ⚠ 共変で固定する（理由は Available の docstring）。
# PEP 695 の `class Available[T]:` でも型検査器は共変と推論するが、
# **推論だと将来の変更で黙って不変へ切り替わり、遠くの呼び出し側で初めて壊れる**。
# 明示しておくと、反変位置へ使うメソッドを足した時点で定義側が落ちる。
T_co = TypeVar("T_co", covariant=True)


class MissingKind(Enum):
    """値が無い理由の種類。表示文字列との対応は画面側（3b-5）で決める。"""

    # ? データ不足 — 値そのものが取れていない（設計 3-3章）
    DATA_INSUFFICIENT = "data_insufficient"
    # ? 比較条件変更 — 値はあるが比較条件が一致しない（設計 4-1-6章）
    COMPARISON_BASIS_CHANGED = "comparison_basis_changed"
    # 判定不能 — Red Flag の入力が確定できない（設計 6-3-1章・10-9章。
    # `不成立` と混ぜない）
    UNDETERMINABLE = "undeterminable"
    # 算出対象外 — 値は取れているが、経済的に通常の指標が成立しない（設計 3-3章）
    NOT_APPLICABLE = "not_applicable"
    # 分母0 — 分母が所定条件を満たして厳密に0（設計 4-1-10-1章）
    ZERO_DENOMINATOR = "zero_denominator"


@dataclass(frozen=True)
class Available(Generic[T_co]):
    """値あり。

    ⚠ **型変数は共変**（`Available[QuarterValue]` を `Available[object]` として渡せる）。
    `frozen=True` で `value` は読み取り専用なので、共変にしても型として安全。
    2026-09-11 までは不変で、`Datum[object]` を「どの Datum でも受け取る口」として
    使えなかった（`propagate_not_acquired` がまさにその口）。

    ⚠ **`T_co` を反変位置で受け取るメソッドを足さないこと**
    （例: `def replaced(self, value: T_co) -> "Available[T_co]"`）。足すと共変が
    不健全になる。明示的な共変 `TypeVar` にしてあるので、そのときは
    **この定義の場所で**型検査が落ちる（遠くの呼び出し側ではなく。2026-09-11 に実測）。
    """

    value: T_co


@dataclass(frozen=True)
class Missing:
    """値なし。kind が状態、detail は人が読む理由（ログ・要確認一覧用）。

    ⚠ `needs_review` は `kind` と独立な印である。「要確認一覧へ出す」ことだけを表し、
    `kind` の値からは決まらない。正本には `? データ不足 ＋ 要確認`（設計 4-1-10章）の
    ほかに `判定不能 ＋ 要確認`（設計 6-3-1章）もあるため、
    「DATA_INSUFFICIENT のときだけ立つ」と読んではならない。
    """

    kind: MissingKind
    detail: str = ""
    needs_review: bool = False


def counts_as_insufficient(kind: MissingKind) -> bool:
    """軸・戦略スコアの欠損数へ数えるか（設計 3-1章・3-2章の充足数判定）。

    ⚠ 新しい `MissingKind` を足したときは、必ずこの対応表も更新すること。
    更新し忘れると、軸・戦略スコアの充足数判定が静かにずれる。

    - DATA_INSUFFICIENT: True（4-1-10章。3-2章を参照）
    - COMPARISON_BASIS_CHANGED: True（4-1-6章。値はあるが比較に使えないので欠損と同じ扱い）
    - UNDETERMINABLE: True（6-3-1章。Red Flag の入力が確定できない）
    - NOT_APPLICABLE: False（3-3章。元のウェイトを維持する）
    - ZERO_DENOMINATOR: False（4-1-10-1章。5章で上限へ Clamp する入力になる）
    """
    return kind in (
        MissingKind.DATA_INSUFFICIENT,
        MissingKind.COMPARISON_BASIS_CHANGED,
        MissingKind.UNDETERMINABLE,
    )


class AcquisitionError(Enum):
    """取得失敗の分類。再実行したら結果が変わりうるかで分ける
    （2026-09-01 Datum 契約設計 1節・5節）。"""

    # 429 / timeout / 通信エラー / 5xx — 再実行で解消しうる
    TEMPORARY_ERROR = "temporary_error"
    # 404以外の恒久的4xx — 再実行しても変わらない（技術確認対象）
    REQUEST_ERROR = "request_error"


@dataclass(frozen=True)
class NotAcquired:
    """取りに行って失敗した。データが無いことを意味しない。

    ⚠ `Missing` へ変換してはならない（`? データ不足` に見せない）。
    カバレッジ判定・Score run の incomplete 判定はこの型の有無で行う。
    404 はこの型ではなく `Missing(DATA_INSUFFICIENT)`（データが無いという事実）。
    """

    kind: AcquisitionError
    detail: str = ""


# 共通の受け渡し形式の型別名。後続タスクは注釈にこれを使い、
# 分岐は isinstance(x, Available) で行う
type Datum[T] = Available[T] | Missing | NotAcquired


def propagate_not_acquired(*datums: "Datum[object]") -> NotAcquired | None:
    """多入力の合成規則（Datum 契約設計 1節）。

    1. 入力に NotAcquired が1つでもあれば、結果は NotAcquired（この関数が返す）
    2. kind は TEMPORARY_ERROR を優先。全入力が REQUEST_ERROR のときだけ REQUEST_ERROR
    3. NotAcquired が無ければ None（呼び出し側は通常の処理を続ける）

    detail は最初に見つかった同 kind の入力から引き継ぐ。
    """
    errors = [d for d in datums if isinstance(d, NotAcquired)]
    if not errors:
        return None
    for e in errors:
        if e.kind is AcquisitionError.TEMPORARY_ERROR:
            return e
    return errors[0]
