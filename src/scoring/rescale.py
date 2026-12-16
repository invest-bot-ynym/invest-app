"""演算の直前に `scale` を最小公倍数へ揃える（設計 7-4節。B-1 の T10）。

方式B（FSDS）の正規形は「行ごとに最小の `scale`」を選ぶので、同じタグでも
`1.2` と `1.23` で `scale` が `10` と `100` になる。既存の17箇所は `scale` の
完全一致を要求していて、そのままでは方式B で常時棄却が発動する。

⚠ 「最大の `scale` へ揃える」では実装できない。`AverageEquityValue.scale` は
`2 × opening.scale × closing.scale` なので（`src/scoring/average_equity.py`）、
`scale=100` の値2本から平均を取ると `scale=20000` になり、10のべき乗ではない。
→ 最小公倍数（LCM）へ揃える。すべて正の整数なので LCM は必ず存在し、誤差なく揃う。

⚠ 不変条件（`scale` の完全一致）は緩めない。揃えるのは演算の直前だけで、
由来の側も再スケールしたオブジェクトとして作り直して渡す（設計 7-4節
「不変条件のほうを緩める案は採らない」）。

⚠ このモジュールは実行時にはどのモジュールも import しない（純粋な leaf にする）。
T11・T12 で `src/scoring/fcf.py` などがこのモジュールを import するので、
逆向きの import を持つと循環 import になる。型注釈だけ `TYPE_CHECKING` で
取り込み、オブジェクトの作り直しは `dataclasses.replace` で行う
（`replace` はインスタンスの `__class__` を使うためクラスの import が要らず、
frozen dataclass の `__post_init__` による不変条件の検査もそのまま通る）。

このパッケージ（src/scoring/）は純粋ロジックだけを置く。
HTTP・DB・ファイルを import しない。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.scoring.fcf import FcfQuarter
    from src.scoring.provenance import BalanceValue, QuarterValue

# 64bit の上限・下限。⚠ `src/market/fsds/value_norm.py` の `_INT64_MAX` /
# `_INT64_MIN` と同じ値を、同じ理由でここにも書く（SQLite の INTEGER は
# 8バイトなので `BigInteger` でも 64bit が上限。設計 7-3節 規則7）。
# ⚠ import しないのは、`src/scoring/` が `src/market/` に依存する向きを
# 作らないため。片方を変えるときは両方を揃える。
_INT64_MAX = 2**63 - 1
_INT64_MIN = -(2**63)


class RescaleOverflow(Exception):
    """揃えた結果（`val` または共通 `scale`）が 64bit を超えた。

    ⚠ 行を捨てるのではない。その演算だけを棄却して理由を報告する（設計 7-4節）。
    その指標が `? データ不足` になるだけで、材料の行はそのまま残る。

    ⚠ `ValueError` を継承しない。呼び出し側が「データの性質による演算の棄却」と
    「呼び出しの誤り（割り切れない `scale` など）」を区別できるようにするため。
    """


def _check_scale(scale: int) -> None:
    """入力の scale を検査する。

    下限（1 以上）は `src/scoring/provenance.py` の `check_scale` と同じ規則。
    0 だと実額が全部 0 になり、負数は実額の符号を反転させる。
    ⚠ `check_scale` を import しないのは、上（モジュール docstring）の循環 import を
    避けるため。**規則の同一性は
    `tests/test_scoring_rescale.py::test_provenanceのcheck_scaleと同じ境界で落ちる`
    が守る**（テストからは両方を import できる）。

    上限（64bit）は `check_scale` には無い追加の規則。正常なデータから来た scale が
    64bit を超えることはありえないので、超えていたら呼び出しの誤り（`ValueError`）。
    ⚠ 揃えた先の共通 scale の超過は入力データの性質なので `RescaleOverflow`。
    区別は `_check_common_scale` が持つ。
    """
    if scale < 1:
        raise ValueError(f"scale は 1 以上にしてください: {scale}")
    if scale > _INT64_MAX:
        raise ValueError(f"入力の scale が 64bit を超えています: {scale}")


def _check_common_scale(scale: int) -> None:
    """揃えた先の scale が 64bit に収まるかを検査する。

    ⚠ `val = 0` のときは `val × 倍率 = 0` なので `val` 側の検査をすり抜ける。
    そのままだと DB の `scale` 列（64bit）に収まらないオブジェクトが作れてしまうので、
    `scale` 側で止める。
    ⚠ LCM が大きくなるのは入力データの性質であって呼び出しの誤りではないので、
    `ValueError` ではなく `RescaleOverflow`（設計 7-4節の「揃えた結果が表現できない
    なら、その演算だけを棄却する」を `val` と `scale` の両方へ当てる）。
    """
    if scale > _INT64_MAX:
        raise RescaleOverflow(f"共通 scale が 64bit を超えました: {scale}")


def check_scale_result(scale: int, *, what: str) -> None:
    """揃えたあとの**演算で作った `scale`** が 64bit に収まるかを検査する。

    ⚠ `_check_common_scale` は LCM の結果しか見ない。通分（たすき掛け）のように
    **呼び出し側が `scale` そのものを掛け合わせて作る**経路があり、そこは LCM を
    通らない（`average_stockholders_equity` の `2 × opening.scale × closing.scale`）。
    2026-09-21 の同型の横断列挙で見つけた。

    ⚠ `check_int64_result` と同じく `RescaleOverflow` を投げる（入力データの
    性質であって呼び出しの誤りではない）。
    """
    if scale > _INT64_MAX:
        raise RescaleOverflow(f"{what}が 64bit を超えました: {scale}")


def check_int64_result(val: int, *, what: str) -> None:
    """揃えたあとの**演算の結果**が 64bit に収まるかを検査する（計画 T12 の裁定3）。

    ⚠ `rescale_val` は項ごとの再スケールしか見ない。共通 `scale` へ揃えると
    各項が大きくなるので、**足し算・引き算の結果**が 64bit を超える組が作れて
    しまう（YTD 差分の `cur − prev` など）。境界の定数をこのモジュールに集めて
    おくため、判定もここに置く（⚠ 呼び出し側に数値を直書きさせない）。

    ⚠ `RescaleOverflow` であって `ValueError` ではない。揃えた結果が表現でき
    ないのは**入力データの性質**であって呼び出しの誤りではない（D14 と同じ区別）。
    呼び出し側はその演算だけを棄却して理由を報告する（行は捨てない。設計 7-4節）。
    """
    if not _INT64_MIN <= val <= _INT64_MAX:
        raise RescaleOverflow(f"{what}が 64bit を超えました: {val}")


def common_scale(scales: Sequence[int]) -> int:
    """対象の `scale` の最小公倍数（設計 7-4節）。

    ⚠ `scale` は10のべき乗とは限らない
    （`AverageEquityValue.scale` は `2 × opening.scale × closing.scale`）。
    「最大値へ揃える」では実装できない。
    ⚠ すべて正の整数なので LCM は必ず存在し、誤差なく揃う。

    ⚠ 空の列は `ValueError`。`math.lcm()` は空で `1` を返すが、
    「対象が無いのに共通 scale が 1」は呼び出し側の誤用を隠す。
    ⚠ LCM が 64bit を超えたら `RescaleOverflow`（`val = 0` は `val` 側の検査を
    すり抜けるので、`scale` 側で止める）。
    """
    if len(scales) == 0:
        raise ValueError("common_scale に空の列を渡さないでください")
    for scale in scales:
        _check_scale(scale)
    lcm = math.lcm(*scales)
    _check_common_scale(lcm)
    return lcm


def rescale_val(val: int, *, from_scale: int, to_scale: int) -> int:
    """`val` を `to_scale` へ揃える。

    ⚠ `to_scale % from_scale == 0` を前提にする（LCM なので必ず割り切れる）。
    割り切れないのは呼び出し側の誤用なので `ValueError`
    （データの性質による棄却ではないので `RescaleOverflow` にしない）。
    `val` が 64bit を超えたら `RescaleOverflow`。
    ⚠ `to_scale` が 64bit を超えた場合も `RescaleOverflow`。`common_scale` を
    経由せずに呼ばれる公開関数なので、ここでも単独で守る（`val = 0` だと
    `val` 側の検査をすり抜けるため）。
    """
    _check_scale(from_scale)
    # ⚠ to_scale は共通 scale（LCM）を受けるので、下限は呼び出しの誤り、
    # 上限は入力データの性質として別の例外に分ける
    if to_scale < 1:
        raise ValueError(f"scale は 1 以上にしてください: {to_scale}")
    _check_common_scale(to_scale)
    if to_scale % from_scale != 0:
        raise ValueError(
            f"to_scale が from_scale で割り切れません: "
            f"from_scale={from_scale} to_scale={to_scale}"
        )
    rescaled = val * (to_scale // from_scale)
    if not _INT64_MIN <= rescaled <= _INT64_MAX:
        raise RescaleOverflow(
            f"再スケールした val が 64bit を超えました: "
            f"val={val} from_scale={from_scale} to_scale={to_scale}"
        )
    return rescaled


def rescaled_quarter(q: QuarterValue, *, to_scale: int) -> QuarterValue:
    """`qtrs` と `end` を保ったまま `scale` を揃えた新しい `QuarterValue`。

    ⚠ `inputs`（由来）も同じものを引き継ぐ。`fye_month`・`source_kind`・
    `rules_version` も変わらない（変わるのは `val` と `scale` だけ）。
    """
    if to_scale == q.scale:
        # 揃える必要が無いときは同じオブジェクトを返す。frozen dataclass なので
        # 共有しても後から書き換えられず、作り直すと無駄な再構築と検査が増えるだけ
        return q
    return replace(
        q,
        val=rescale_val(q.val, from_scale=q.scale, to_scale=to_scale),
        scale=to_scale,
    )


def rescaled_balance(b: BalanceValue, *, to_scale: int) -> BalanceValue:
    """`end` と由来を保ったまま `scale` を揃えた新しい `BalanceValue`。

    ⚠ `adopted_tag` / `fact` も変わらない（変わるのは `val` と `scale`
    だけ）。`AdoptedFact` は val / scale を持たないので、由来はそのまま引き継げる。

    株主資本と優先株の控除（`src/scoring/common_equity.py`）が使う。
    ⚠ 再スケールの規則を2ファイルに分けないため、残高用もここに置く（計画 D13）。
    """
    if to_scale == b.scale:
        # rescaled_quarter と同じ理由で、同値のときは作り直さない
        return b
    return replace(
        b,
        val=rescale_val(b.val, from_scale=b.scale, to_scale=to_scale),
        scale=to_scale,
    )


def rescaled_fcf_quarter(q: FcfQuarter, *, to_scale: int) -> FcfQuarter:
    """`qtrs` と `end` を保ったまま `scale` を揃えた新しい `FcfQuarter`。

    ⚠ 構成値（営業CF と CapEx の生値）も同じ `scale` へ揃える。
    `FcfQuarter.__post_init__` が `scale == operating_cf.scale == capex.raw.scale` を
    要求しているので、本体の `scale` だけ揃えたオブジェクトは作れない。

    `CapexNormalization.normalized_val` は生値の絶対値、`changed` は生値の符号で
    決まる。再スケールの倍率は正なので符号は変わらず `changed` はそのままでよく、
    `normalized_val` だけ揃えた生値の絶対値で作り直す。
    """
    if to_scale == q.scale:
        # rescaled_quarter と同じ理由で、同値のときは作り直さない
        return q
    operating_cf = rescaled_quarter(q.operating_cf, to_scale=to_scale)
    capex_raw = rescaled_quarter(q.capex.raw, to_scale=to_scale)
    capex = replace(q.capex, raw=capex_raw, normalized_val=abs(capex_raw.val))
    return replace(
        q,
        val=rescale_val(q.val, from_scale=q.scale, to_scale=to_scale),
        scale=to_scale,
        operating_cf=operating_cf,
        capex=capex,
    )
