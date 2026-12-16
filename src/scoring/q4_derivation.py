"""加算項目の Q4 導出: Q4 = FY − (Q1+Q2+Q3)（設計 4-1-12章）。

- 対象は quarterization_method = fy_minus_q1q2q3_allowed の項目だけ
  （営業CF・CapEx はこの経路を使わない。4-1-13章「二重に導出する経路を作らない」）
- frame のラベルでは判断しない。end と qtrs（決算期末グリッド上の位置）で検査する
  （設計 6-0節・12-7-6章。⚠ start は無いので日数では測らない）
- ⚠ 呼び出し側の約束: 入力4件は 4-1-5-1章の Point-in-time 選択を
  通過済みであること（手順6）。ここでは再検査しない
- 導出値は financial_facts に保存しない（手順8。呼び出し側の約束）
- 報告された Q4 があるときは報告値を採る（手順9。normalize が守る）
- ⚠ 呼び出し側の約束: タグが fy_minus_q1q2q3_allowed（加算項目）として
  許可されているかは、この `derive_q4` / `resolve_q4` のどちらでも検査しない。
  手順1で見るのは4件のタグ・unit が揃っていることだけで、
  「そのタグを導出に使ってよいか」は見ていない。営業CF・CapEx のタグを
  4件揃えて渡せば機械的に Q4 を計算してしまう（4-1-13章が禁じる
  二重導出の経路を、この関数自身は防がない）。許可リストの判定は
  呼び出し側（tag_selection.py の Quarterization）の責務
"""

from dataclasses import dataclass
from datetime import date, datetime

from src.scoring.periods import (
    grid_index,
    is_consecutive_on_grid,
    is_full_year,
    is_quarter,
)
from src.scoring.provenance import AdoptedFact, QuarterValue, SourceKind, check_val
from src.scoring.rescale import (
    RescaleOverflow,
    check_int64_result,
    common_scale,
    rescale_val,
)
from src.scoring.values import Available, Missing, MissingKind


@dataclass(frozen=True)
class PeriodInput:
    """導出の入力1件（Point-in-time 選択済みの報告値）。

    acceptance（naive UTC）を必須で持つ——手順6の「提出日時が取れない入力が
    あれば導出しない」を型で守る（acceptance の無い候補は select_fact が
    既に除外しているので、ここへ来る値には必ずある）。

    期間は `(end, qtrs, fye_month)` で持つ（設計 6-0節。⚠ start は持たない）。
    qtrs は報告者が申告した期間数（四半期単独＝1・通年＝4）、fye_month は
    その行を載せる決算期末グリッドの月（`sub.fye` から選んだ値。設計 12-7-2章）。
    ⚠ fye_month は呼び出し側が行ごとに決める。ここで推測しない。
    """

    tag: str
    unit: str
    scale: int
    end: date
    qtrs: int
    fye_month: int
    val: int
    accn: str
    acceptance: datetime

    def __post_init__(self) -> None:
        # CandidateFact・AdoptedFact と同じ規則（naive UTC。2026-09-01 pl）
        if self.acceptance.tzinfo is not None:
            raise ValueError("acceptance は naive UTC にしてください")
        # 型注釈は int だが実行時には検証していないため、provenance.py の
        # QuarterValue 等と同じ規則を共有する（判定式を2箇所に書かない）
        check_val(self.val)
        # グリッドの月が範囲外だと連続性の判定そのものが成り立たない
        # （QuarterValue と同じ規則。導出の途中ではなく構築時に落とす）
        if not 1 <= self.fye_month <= 12:
            raise ValueError(f"fye_month は 1〜12 にしてください: {self.fye_month}")

    def adopted(self) -> AdoptedFact:
        # 方式B の行に start は無い（設計 6-0節）。期間の判別は qtrs が担う
        return AdoptedFact(
            tag=self.tag, unit=self.unit, accn=self.accn,
            start=None, end=self.end, acceptance=self.acceptance,
            qtrs=self.qtrs,
        )


def derive_q4(
    *, fy: PeriodInput, q1: PeriodInput, q2: PeriodInput, q3: PeriodInput
) -> Available[QuarterValue] | Missing:
    """4-1-12章 手順1〜5・7・10。1つでも通らなければ導出しない。"""
    quarters = (q1, q2, q3)

    # 手順1: 同じものを測っていること（タグ・unit。通貨は unit が持つ）。
    # ⚠ scale はここでは見ない。scale は「何を測ったか」ではなく表現の細かさで、
    # 方式B は行ごとに最小の scale を選ぶため一致を要求すると導出が常時できなく
    # なる（設計 7-4節）。引き算の直前に共通 scale（LCM）へ揃える
    identities = {(p.tag, p.unit) for p in (fy, *quarters)}
    if len(identities) > 1:
        return Missing(MissingKind.DATA_INSUFFICIENT, "q4_inputs_not_identical")

    # 4件が同じ決算期末グリッドに載っていること。揃っていなければ導出しない
    # （TtmValue と同じ理由＝決算期の変更をまたいだ導出を作らない。
    # 設計 12-7-2章 (1)(B)「どちらのグリッドにも載らない行は寄せずに落とす」）
    if len({p.fye_month for p in (fy, *quarters)}) > 1:
        return Missing(MissingKind.DATA_INSUFFICIENT, "q4_inputs_fye_month_mismatch")
    fye_month = fy.fye_month

    # 各 Q が四半期単独であること（4-1-3章 手順2。
    # 旧 `is_quarter_length(start, end)` の置き換え。設計 12-7-6章）
    for q in quarters:
        if not is_quarter(q.qtrs):
            return Missing(MissingKind.DATA_INSUFFICIENT, "quarter_length")

    # 手順2: FY が Q1 から始まること。start が無いのでグリッド上の位置で見る
    # （Q1 が年度の最初の四半期＝grid_index が 1。グリッドに載らない end も
    # ここで落ちる。設計 12-7-5章の `fp` の数え方と同じ）
    if grid_index(q1.end, fye_month=fye_month) != 1:
        return Missing(MissingKind.DATA_INSUFFICIENT, "fy_start_mismatch")

    # 手順3: Q1→Q2→Q3 の連続（グリッド判定 ＋ 89〜92日。設計 12-7-3章）。
    # ⚠ 期間の重なりは end だけでは表せないので、グリッド上で隣り合わない組
    # （飛び・逆順・同じ点）をすべて不採用にする
    if not (
        is_consecutive_on_grid(q1.end, q2.end, fye_month=fye_month)
        and is_consecutive_on_grid(q2.end, q3.end, fye_month=fye_month)
    ):
        return Missing(MissingKind.DATA_INSUFFICIENT, "quarters_not_consecutive")

    # 手順4: FY 全体が通年（旧 `is_fy_length` の置き換え＝`qtrs == 4`）
    if not is_full_year(fy.qtrs):
        return Missing(MissingKind.DATA_INSUFFICIENT, "fy_duration")

    # 手順5: 仮想 Q4 が四半期1本に収まること
    # ＝ FY の end が Q3 の次のグリッド点であること（2四半期ぶん残る構成を弾く）
    if not is_consecutive_on_grid(q3.end, fy.end, fye_month=fye_month):
        return Missing(MissingKind.DATA_INSUFFICIENT, "derived_q4_length")

    # 引き算の直前に4本の共通 scale（LCM）へ揃える（設計 7-4節）。
    # ⚠ 揃えた結果が 64bit を超えたら、この導出だけを棄却する（行は捨てない）
    try:
        to_scale = common_scale([p.scale for p in (fy, *quarters)])
        fy_val, q1_val, q2_val, q3_val = (
            rescale_val(p.val, from_scale=p.scale, to_scale=to_scale)
            for p in (fy, q1, q2, q3)
        )
        # ⚠ 各項が収まっても、差そのものが 64bit を超えうる（計画 D17。
        # 2026-09-21 の Full Review で未適用が判明）
        q4_val = fy_val - (q1_val + q2_val + q3_val)
        check_int64_result(q4_val, what="共通scaleへ揃えて取ったQ4の差")
    except RescaleOverflow:
        return Missing(MissingKind.DATA_INSUFFICIENT, "q4_rescale_overflow")

    # 手順7・10: 導出して由来4件を残す。
    # 導出される Q4 は四半期単独（qtrs=1）。グリッドは材料から引き継ぐ
    return Available(
        QuarterValue(
            end=fy.end,
            qtrs=1,
            fye_month=fye_month,
            val=q4_val,
            scale=to_scale,
            source_kind=SourceKind.FY_LESS_Q1Q2Q3,
            inputs=(fy.adopted(), q1.adopted(), q2.adopted(), q3.adopted()),
        )
    )


def resolve_q4(
    *,
    reported_q4: QuarterValue | None,
    fy: PeriodInput,
    q1: PeriodInput,
    q2: PeriodInput,
    q3: PeriodInput,
) -> Available[QuarterValue] | Missing:
    """手順9を関数として固定する: 報告された Q4 が FY・Q1〜Q3 と整合していれば
    報告値を採り、無いときだけ導出する。呼び出し側の順序ミスで導出値が報告値を
    上書きする経路を作らない。

    ⚠ 報告値は無条件には採らない（レビュー指摘対応・2026-09-07）。
    タグ・unit・期間が FY・Q1〜Q3 と食い違う `reported_q4` を渡されると、
    導出すべき対象と無関係な値が「正常な Q4」として優先されてしまうため、
    採用前に照合する。照合に失敗したら `derive_q4` へフォールバックせず
    `Missing` を返す（導出値で埋めると報告値の矛盾が隠れる）。
    """
    if reported_q4 is not None:
        # 実際に測っているものが同じか（タグ・unit。手順1と同じ考え方）。
        # QuarterValue の由来（inputs）はタグ・unit が単一である不変条件を
        # `__post_init__` で保証済みなので、先頭1件から取れば足りる。
        # ⚠ scale は見ない（手順1と同じ理由。設計 7-4節）。報告値はそのまま
        # 採るだけで引き算も比較もしないので、ここで揃え直す必要は無い
        # （設計 7-4節「演算の直前に揃える」。揃えるのは TTM を組む段）
        reported_tag = reported_q4.inputs[0].tag
        reported_unit = reported_q4.inputs[0].unit
        identities = {(p.tag, p.unit) for p in (fy, q1, q2, q3)}
        identities.add((reported_tag, reported_unit))
        if len(identities) != 1:
            return Missing(MissingKind.DATA_INSUFFICIENT, "reported_q4_identity_mismatch")

        # 期間が Q4 の位置にあるか（FY の end で終わる四半期単独で、かつ
        # Q3 の次のグリッド点。`derive_q4` 手順5の仮想 Q4 の決め方と同じ考え方に
        # 揃える。⚠ 旧実装の「start が Q3 の終わりの翌日」は start が無いので
        # 使えない。end・qtrs・グリッドの3つで同じ位置を表す）
        if (
            reported_q4.end != fy.end
            or not is_quarter(reported_q4.qtrs)
            or reported_q4.fye_month != fy.fye_month
            or not is_consecutive_on_grid(
                q3.end, reported_q4.end, fye_month=fy.fye_month
            )
        ):
            return Missing(MissingKind.DATA_INSUFFICIENT, "reported_q4_period_mismatch")

        return Available(reported_q4)
    return derive_q4(fy=fy, q1=q1, q2=q2, q3=q3)
