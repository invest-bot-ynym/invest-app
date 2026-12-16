"""FCF の正規化と期間一致（3b-2 Task 4。正本 4-1-8章 831〜882行）。

`FCF = Operating Cash Flow − 正規化した Capital Expenditure`。

- CapEx は「支出額の正の絶対値」へ正規化してから引く。正規化前後の値が
  変わったかは `CapexNormalization` に生値と両方残す（`dataclasses.replace` で
  `QuarterValue.val` を書き換えない）
- FCF は、営業CF と CapEx の `(end, qtrs)` が完全一致する組でだけ計算する
  （許容差0日。858行「ずらし・切り詰め・按分・推定はしない」）。
  ⚠ 期間の正本は `(end, qtrs)`（設計 6-0節。`start` は持たない）
- TTM は、営業CF の TTM と CapEx の TTM を別々に作って引き算しない。
  期間の揃った FCF 四半期を4本組んでから合計する（865〜867行）
- 由来は構成要素ごとに分けて持つ（単一の `source_kind` を付けない。869〜875行）

このパッケージ（src/scoring/）は純粋ロジックだけを置く。
HTTP・DB・ファイルを import しない。
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from src.scoring.periods import is_consecutive_on_grid, is_quarter
from src.scoring.provenance import QuarterValue, SourceKind, check_scale, check_val
from src.scoring.rescale import (
    RescaleOverflow,
    check_int64_result,
    common_scale,
    rescaled_fcf_quarter,
    rescaled_quarter,
)
from src.scoring.values import Available, Missing, MissingKind


@dataclass(frozen=True)
class CapexNormalization:
    """CapEx の正規化記録。raw は不変のまま残す（正本 843行）。"""

    raw: QuarterValue
    normalized_val: int
    changed: bool

    def __post_init__(self) -> None:
        if type(self.changed) is not bool:
            raise ValueError(f"changedはbool型である必要があります: {self.changed!r}")
        check_val(self.normalized_val)
        expected_normalized = abs(self.raw.val)
        if self.normalized_val != expected_normalized:
            raise ValueError(
                f"normalized_valが絶対値と一致しません: "
                f"normalized_val={self.normalized_val} 期待={expected_normalized}"
            )
        expected_changed = self.raw.val < 0
        if self.changed != expected_changed:
            raise ValueError(
                f"changedが符号と一致しません: changed={self.changed} 期待={expected_changed}"
            )


def normalize_capex(quarter: QuarterValue) -> CapexNormalization:
    """CapExを支出額の正の絶対値へ正規化する（正本 835〜843行）。"""
    return CapexNormalization(
        raw=quarter,
        normalized_val=abs(quarter.val),
        changed=quarter.val < 0,
    )


@dataclass(frozen=True)
class FcfQuarter:
    """FCF 1四半期ぶん。由来は営業CFとCapExで別々に持つ（単一のsource_kindを付けない）。

    期間の正本は `(end, qtrs)`（設計 6-0節）。fye_month は決算期末グリッドの月で、
    連続性の判定にそのグリッドが要るので四半期自身が持つ（設計 12-7節。計画 D5）。
    """

    end: date
    qtrs: int
    fye_month: int
    val: int
    scale: int
    operating_cf: QuarterValue
    capex: CapexNormalization

    def __post_init__(self) -> None:
        check_val(self.val)
        check_scale(self.scale)
        if (self.end, self.qtrs) != (self.operating_cf.end, self.operating_cf.qtrs):
            raise ValueError("FcfQuarterの期間と営業CFの期間が一致しません")
        if (self.end, self.qtrs) != (self.capex.raw.end, self.capex.raw.qtrs):
            raise ValueError("FcfQuarterの期間とCapExの期間が一致しません")
        # 連続性はこのグリッドの上で判定する。材料と違うグリッドを持たせると、
        # 同じ end でも別の位置の点として扱われる（設計 12-7-3章）
        if self.fye_month != self.operating_cf.fye_month:
            raise ValueError("FcfQuarterのfye_monthと営業CFのfye_monthが一致しません")
        # ⚠ CapEx 側も見る（2026-09-21 の Full Review で指摘）。営業CF 側だけ
        # 見ていたので、グリッドの月が違う CapEx を引いた値が不変条件を
        # 通過していた（`build_fcf_quarters` でも組む前に弾く）
        if self.fye_month != self.capex.raw.fye_month:
            raise ValueError("FcfQuarterのfye_monthとCapExのfye_monthが一致しません")
        if self.scale != self.operating_cf.scale:
            raise ValueError("FcfQuarterのscaleと営業CFのscaleが一致しません")
        if self.scale != self.capex.raw.scale:
            raise ValueError("FcfQuarterのscaleとCapExのscaleが一致しません")
        expected_val = self.operating_cf.val - self.capex.normalized_val
        if self.val != expected_val:
            raise ValueError(
                f"FcfQuarterのvalが営業CF-CapExと一致しません: "
                f"val={self.val} 期待={expected_val}"
            )


def _index_by_period(
    quarters: Sequence[QuarterValue],
) -> dict[tuple[date, int], QuarterValue] | None:
    """(end, qtrs) をキーに索引する。同一期間の候補が2件以上あれば None。"""
    index: dict[tuple[date, int], QuarterValue] = {}
    for q in quarters:
        key = (q.end, q.qtrs)
        if key in index:
            return None
        index[key] = q
    return index


def build_fcf_quarters(
    operating: Sequence[QuarterValue], capex: Sequence[QuarterValue]
) -> tuple[FcfQuarter, ...] | Missing:
    """営業CFとCapExを期間キーで組み、期間が一致する組だけでFCF四半期を作る。

    ⚠ これは呼び出し側が選んだ候補列を受け取るだけ。5本以上の候補から
    最新の連続4本を選ぶ責務はこの関数に無い
    （Task 9 が `normalize_period_metric` のTTM構成四半期をそのまま渡す）。

    責務（正本 856〜864行。「除外」と「全体をMissing」を取り違えない）:
    - 片方の列にしかない期間 → その期間だけ除外して続ける
    - endが1日でもずれる・qtrsが違う → (end, qtrs) の完全一致で組むため
      自然に組にならず除外される（ずらし・切り詰め・按分・推定はしない）
    - 同一(end, qtrs)の候補がどちらかの列に2件以上 → 全体をMissing
      （入力そのものの異常なので黙って捨てない）
    - 組んだ相手とscaleが違う → 共通scale（LCM）へ揃えてから組む（設計 7-4節）。
      ⚠ 方式Bは行ごとにscaleが変わるので、揃っていないことを理由に捨てない
    - 揃えた結果が64bitを超える → 全体をMissing（表せない値があったことを
      黙って1期間ぶん落として隠さない。設計 7-4節「その演算だけを棄却する」）
    """
    operating_by_period = _index_by_period(operating)
    if operating_by_period is None:
        return Missing(MissingKind.DATA_INSUFFICIENT, "営業CFの期間キーが重複しています")
    capex_by_period = _index_by_period(capex)
    if capex_by_period is None:
        return Missing(MissingKind.DATA_INSUFFICIENT, "CapExの期間キーが重複しています")

    # 入力順によらない完全な決定順序にするため、(end, qtrs)の昇順で組む
    shared_periods = sorted(set(operating_by_period) & set(capex_by_period))
    quarters = []
    for period in shared_periods:
        op = operating_by_period[period]
        cap = capex_by_period[period]
        # 営業CFとCapExの2本で共通scaleを取り、揃えてから引く（設計 7-4節）。
        # ⚠ 由来（operating_cf・capex.raw）も揃った状態で渡す。
        # `FcfQuarter.__post_init__` のscale一致は緩めない
        # ⚠ グリッドの月が違う組を引き算しない（2026-09-21 の Full Review で
        # 指摘・実測で素通りを確認）。期間キーは `(end, qtrs)` だけなので、
        # 決算期末グリッドが違う営業CFと CapEx が同じ期間キーで組になりうる。
        # そのまま引くと、`FcfQuarter` は営業CF 側の月だけを持って通過する。
        if op.fye_month != cap.fye_month:
            return Missing(
                MissingKind.DATA_INSUFFICIENT,
                "営業CFとCapExのfye_monthが一致しません",
            )
        try:
            to_scale = common_scale([op.scale, cap.scale])
            op = rescaled_quarter(op, to_scale=to_scale)
            cap = rescaled_quarter(cap, to_scale=to_scale)
            normalized_capex = normalize_capex(cap)
            # ⚠ 項ごとの再スケールが収まっても、差そのものが 64bit を超えうる
            # （計画 D17。2026-09-21 の Full Review で未適用が判明）
            fcf_val = op.val - normalized_capex.normalized_val
            check_int64_result(fcf_val, what="共通scaleへ揃えて取ったFCF四半期の差")
        except RescaleOverflow:
            return Missing(
                MissingKind.DATA_INSUFFICIENT,
                "営業CFとCapExのscaleを揃えると64bitを超えます",
            )
        quarters.append(
            FcfQuarter(
                end=period[0],
                qtrs=period[1],
                # グリッドは営業CF側から引き継ぐ（上で一致を確かめてある）
                fye_month=op.fye_month,
                val=fcf_val,
                scale=to_scale,
                operating_cf=op,
                capex=normalized_capex,
            )
        )
    return tuple(quarters)


@dataclass(frozen=True)
class FcfTtm:
    """FCF TTM。quarters は end 昇順の4本、val はその合計（正本 865〜867行）。

    連続性の検査は組み立て側（`build_fcf_ttm`）が行い、ここでは既存の
    `TtmValue` と同じ形で本数・順序・重複・グリッド上の連続性・scale統一・
    合計を守る。
    """

    quarters: tuple[FcfQuarter, ...]
    val: int
    scale: int

    def __post_init__(self) -> None:
        check_val(self.val)
        check_scale(self.scale)
        if len(self.quarters) != 4:
            raise ValueError(f"FCF TTMは4本（実際 {len(self.quarters)}本）")
        # TTMを組める条件は、4点それぞれにqtrs=1の値が在ること（設計 12-7-3章）。
        # qtrs=2等をそのまま4本並べても連続性・グリッドの検査は通ってしまうため、
        # ここで先に弾く
        if any(not is_quarter(q.qtrs) for q in self.quarters):
            raise ValueError("FCF TTMの四半期はqtrsが1である必要があります")
        ends = [q.end for q in self.quarters]
        if ends != sorted(ends) or len(set(ends)) != 4:
            raise ValueError("FCF TTMの四半期はendの厳密昇順")
        # 決算期を変更した企業で、変更前後の四半期が1つの窓へ混ざるのを止める
        # （設計 12-7-2 (1)(B)）。⚠ 下の連続性の判定がこのグリッドを使うので、
        # グリッドが揃っていることを先に確かめる
        if len({q.fye_month for q in self.quarters}) != 1:
            raise ValueError(
                "FCF TTMの四半期が同じ決算期末グリッドに載っていません"
                "（決算期の変更をまたいだ窓は組まない。設計 12-7-2 (1)(B)）"
            )
        for prev, nxt in zip(self.quarters, self.quarters[1:]):
            if not is_consecutive_on_grid(prev.end, nxt.end, fye_month=prev.fye_month):
                raise ValueError(
                    "FCF TTMの四半期が連続していません"
                    "（グリッド上で隣り合い、かつ89〜92日である必要があります）"
                )
        if any(q.scale != self.scale for q in self.quarters):
            raise ValueError("FCF TTMと四半期のscaleが揃っていません")
        quarters_sum = sum(q.val for q in self.quarters)
        if self.val != quarters_sum:
            raise ValueError(
                f"FCF TTMのvalが四半期の合計と一致しません: "
                f"val={self.val} 合計={quarters_sum}"
            )

    @property
    def has_derived(self) -> bool:
        """4四半期ぶんの構成要素8件のうちreported_3m以外が1件でもあるか
        （正本 876〜879行）。"""
        sources = [q.operating_cf.source_kind for q in self.quarters] + [
            q.capex.raw.source_kind for q in self.quarters
        ]
        return any(source is not SourceKind.REPORTED_3M for source in sources)


def build_fcf_ttm(quarters: Sequence[FcfQuarter]) -> Available[FcfTtm] | Missing:
    """4本のFcfQuarterをFcfTtmへまとめる（正本 865行）。

    本数だけで通さない。endの厳密昇順・重複なし・決算期末グリッドの統一・
    グリッド上の連続性を検証し、窓の4本の共通scale（LCM）へ揃えてから組む
    （設計 7-4節。⚠ scaleが違うことを理由に棄却しない）。
    """
    if len(quarters) != 4:
        return Missing(
            MissingKind.DATA_INSUFFICIENT, f"FCF四半期が4本ではありません（実際{len(quarters)}本）"
        )
    ordered = tuple(sorted(quarters, key=lambda q: q.end))
    ends = [q.end for q in ordered]
    if len(set(ends)) != 4:
        return Missing(MissingKind.DATA_INSUFFICIENT, "FCF四半期のendが重複しています")
    # ⚠ `FcfTtm.__post_init__` の不変条件はここで先に検査する（検査を落とすと
    # 組み立て側の契約が「Missingを返す」から「ValueErrorを投げる」へ変わる）
    if any(not is_quarter(q.qtrs) for q in ordered):
        return Missing(MissingKind.DATA_INSUFFICIENT, "FCF四半期のqtrsが1ではありません")
    if len({q.fye_month for q in ordered}) != 1:
        return Missing(
            MissingKind.DATA_INSUFFICIENT,
            "FCF四半期が同じ決算期末グリッドに載っていません",
        )
    for prev, nxt in zip(ordered, ordered[1:]):
        if not is_consecutive_on_grid(prev.end, nxt.end, fye_month=prev.fye_month):
            return Missing(MissingKind.DATA_INSUFFICIENT, "FCF四半期が連続していません")
    # 窓の4本で共通scaleを取り、揃えた四半期から組み立てる（設計 7-4節）。
    # ⚠ 揃えないまま合計すると `FcfTtm.__post_init__` のscale統一で落ちる。
    # `rescaled_fcf_quarter` は構成値（営業CF・CapEx）も同じscaleへ揃える
    try:
        to_scale = common_scale([q.scale for q in ordered])
        rescaled = tuple(rescaled_fcf_quarter(q, to_scale=to_scale) for q in ordered)
        # ⚠ 4本それぞれが収まっても、合計が 64bit を超えうる（計画 D17）
        val = sum(q.val for q in rescaled)
        check_int64_result(val, what="共通scaleへ揃えて取ったFCF TTMの合計")
    except RescaleOverflow:
        return Missing(
            MissingKind.DATA_INSUFFICIENT, "FCF四半期のscaleを揃えると64bitを超えます"
        )
    return Available(FcfTtm(quarters=rescaled, val=val, scale=to_scale))
