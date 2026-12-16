"""正規化済みの値に付ける由来（3b-0）。

どの銘柄がどの経路の値で評価されたかを後から追えなくすると、
誤りが見つかったときに影響範囲を切り出せない（設計 4-1-12章・10-9-2章）。
だから値には必ず由来を付けて受け渡す。

- `source_kind` は3値のまま（`reported` / `derived` へ畳まない。設計 4-1-13章 手順7）
- 採用タグ・accn・期間を `AdoptedFact` として残す（設計 4-1-4章）
"""

from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum

from src.scoring.periods import is_consecutive_on_grid, is_quarter

# 採用規則の version（設計 4-1-5-1章 b が Score run への保存を要求する）。
# 設計書の規則を変えたら、この値も変える（過去の結果と混ざらないようにする）
RULES_VERSION = "3s-2026-08-30"


class SourceKind(Enum):
    """四半期値の作られ方（設計 4-1-13章 手順7の表そのまま）。"""

    REPORTED_3M = "reported_3m"          # 3か月ぶんが直接報告されていた
    YTD_DIFFERENCE = "ytd_difference"    # 累計の差分で作った（4-1-13章）
    FY_LESS_Q1Q2Q3 = "fy_less_q1q2q3"    # 通年から3四半期を引いて作った（4-1-12章）


# source_kind ごとの由来の件数（reported=その1件 / 差分=累計2件 / Q4導出=FY+3Q）。
# 対応が崩れた由来を保存すると影響範囲の切り出しが壊れるので、生成時に検証する
_INPUT_COUNTS = {
    SourceKind.REPORTED_3M: 1,
    SourceKind.YTD_DIFFERENCE: 2,
    SourceKind.FY_LESS_Q1Q2Q3: 4,
}


@dataclass(frozen=True)
class AdoptedFact:
    """採用した報告値1件の由来。start は残高（instant）では None。

    acceptance は SEC 受理日時（naive UTC）。Point-in-time の採用根拠を
    後から検証するために必須（設計 4-1-12章 手順10・4-1-13章 手順7）。

    qtrs は報告者が申告した期間数（`0` が時点残高・`1` が四半期単独。
    設計 6-3節）。FSDS には開始日が無く start が常に None になるので、
    期間の判別は qtrs が担う（設計 6-0節）。
    ⚠ **由来側の qtrs は省略可のまま**（`CandidateFact.qtrs` は B-2 で必須に
    なったが、`AdoptedFact` は導出値も含む由来の記録で、期間を申告できない
    生成元が残っている）。省略された由来は `BalanceValue.__post_init__` が
    従来どおり start で instant を検査する。
    ⚠ **`start` は由来の記録として残す**（報告値の原文に開始日があれば残す。
    FSDS 由来は None）。
    """

    tag: str
    unit: str
    accn: str
    start: date | None
    end: date
    acceptance: datetime
    qtrs: int | None = None

    def __post_init__(self) -> None:
        # naive UTC を型で守る。aware を混ぜると as_of との比較が
        # TypeError になるか、暗黙のローカル時刻解釈で順序が狂う
        if self.acceptance.tzinfo is not None:
            raise ValueError("acceptance は naive UTC にしてください")


def check_scale(scale: int) -> None:
    """scale は 1 以上（旧 frames 取り込みの parse_frame と同じ規則。B-5 で撤去）。

    0 だと実額が全部 0 になり読み出しでゼロ除算する。負数も無意味。
    導出値はこの共通型が最初の関門になるので、ここでも同じ規則を守る。
    """
    if scale < 1:
        raise ValueError(f"scale は 1 以上にしてください: {scale}")


def check_val(val: int) -> None:
    """val は int（旧 companyconcept 取り込みの `_to_fact` と同じ規則。B-5 で撤去）。

    型注釈は `int` だが実行時には検証していないため、`None` や小数を積んだ
    オブジェクトが作れてしまう。`bool` は `int` のサブクラスなので
    `isinstance(val, int)` だけでは通ってしまい、別途弾く必要がある。
    """
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(f"val は int にしてください: {val!r}")


@dataclass(frozen=True)
class QuarterValue:
    """正規化済みの四半期1本。val は scale 倍整数（実額 = val / scale）。

    期間の正本は `(end, qtrs)`（設計 6-0節）。FSDS に開始日は無く、
    qtrs からも厳密には復元できないので start は持たない。
    qtrs は報告者が申告した期間数で、`1` が四半期単独（設計 6-3節）。
    fye_month は決算期末グリッドの月（1..12）。連続性の判定にそのグリッドが
    要るので、四半期自身が持つ（設計 12-7節）。

    inputs は材料になった報告値の由来。直接報告なら1件、累計の差分なら2件、
    FY − (Q1+Q2+Q3) なら4件（設計 4-1-12章 手順10。生成時に検証する）。
    rules_version は作ったときの採用規則の version。
    """

    end: date
    qtrs: int
    fye_month: int
    val: int
    scale: int
    source_kind: SourceKind
    inputs: tuple[AdoptedFact, ...]
    rules_version: str = RULES_VERSION

    def __post_init__(self) -> None:
        check_val(self.val)
        check_scale(self.scale)
        # qtrs は 0〜4 だけ（設計 6-2節）。実データには 5〜113 の値があり、
        # 弾かないと期間の解釈が壊れる
        if not 0 <= self.qtrs <= 4:
            raise ValueError(f"qtrs は 0〜4 にしてください: {self.qtrs}")
        # グリッドの月が範囲外だと連続性の判定そのものが成り立たない
        if not 1 <= self.fye_month <= 12:
            raise ValueError(f"fye_month は 1〜12 にしてください: {self.fye_month}")
        expected = _INPUT_COUNTS[self.source_kind]
        if len(self.inputs) != expected:
            raise ValueError(
                f"{self.source_kind.value} の由来は {expected}件"
                f"（実際 {len(self.inputs)}件）"
            )
        # 値や期間と無関係な由来を混ぜさせない。source_kind ごとの完全な
        # 検証は範囲外だが、tag と unit が揃っていることだけは共通に守る
        tags = {fact.tag for fact in self.inputs}
        if len(tags) != 1:
            raise ValueError(f"四半期の由来タグが揃っていません: {sorted(tags)}")
        units = {fact.unit for fact in self.inputs}
        if len(units) != 1:
            raise ValueError(f"四半期の由来unitが揃っていません: {sorted(units)}")


@dataclass(frozen=True)
class TtmValue:
    """TTM 1本。quarters は end 昇順の4本、val はその合計。

    4本ぶんの source_kind と入力 accn は quarters が持つ（設計 4-1-13章末尾）。
    本数・順序・scale 統一・タグ整合に加え、4本が決算期末グリッド上で
    連続していることも守る。⚠ 連続性は組み立て側（normalize の assemble_ttms）
    でも見ているが、型を直接使う経路が素通りしていた（B-1 のレビュー R18）。
    """

    quarters: tuple[QuarterValue, ...]
    val: int
    scale: int
    adopted_tag: str

    def __post_init__(self) -> None:
        check_val(self.val)
        check_scale(self.scale)
        if len(self.quarters) != 4:
            raise ValueError(f"TTM は4本（実際 {len(self.quarters)}本）")
        # TTM は四半期単独4本の合計。半期や累計が混ざった窓は「比較不能な TTM」
        # ではなく TTM ではないので、値として作らせない
        # （設計 12-7-3章「TTM を組める条件」＝連続4点のそれぞれに qtrs=1 の値が在ること）
        if not all(is_quarter(q.qtrs) for q in self.quarters):
            raise ValueError(
                "TTM の四半期が単独期間（qtrs=1）ではありません"
                f"（実際 {[q.qtrs for q in self.quarters]}。設計 12-7-3章）"
            )
        ends = [q.end for q in self.quarters]
        if ends != sorted(ends) or len(set(ends)) != 4:
            raise ValueError("TTM の四半期は end の厳密昇順")
        if any(q.scale != self.scale for q in self.quarters):
            raise ValueError("TTM と四半期の scale が揃っていません")
        # 決算期を変更した企業で、変更前後の四半期が1つの窓へ混ざるのを止める
        # （設計 12-7-2 (1)(B)「どちらのグリッドにも載らない行は寄せずに落とす」）
        if len({q.fye_month for q in self.quarters}) != 1:
            raise ValueError(
                "TTM の四半期が同じ決算期末グリッドに載っていません"
                "（決算期の変更をまたいだ窓は組まない。設計 12-7-2 (1)(B)）"
            )
        # 4本がグリッド上で隣り合っていること（設計 12-7-3章「TTM を組める条件」）。
        # 組み立て側（normalize の assemble_ttms）でも見ているが、型を直接使う
        # 経路が空いていた（B-1 の Codex レビュー R18）。抜けた窓を通すと、
        # 本数も合計も辻褄が合ったまま12か月ぶんでない TTM になる
        fye_month = self.quarters[0].fye_month
        if not all(
            is_consecutive_on_grid(
                self.quarters[i].end,
                self.quarters[i + 1].end,
                fye_month=fye_month,
            )
            for i in range(3)
        ):
            raise ValueError(
                "TTM の四半期がグリッド上で連続していません"
                f"（実際 {[q.end.isoformat() for q in self.quarters]}。設計 12-7-3章）"
            )
        # タグ固定（4-1-4-1章）は「4本を同じタグで組む」ことが本体なので、
        # 由来のタグが adopted_tag と違う四半期が混ざったら組ませない。
        # 混在したまま通すと、由来を見ないかぎり気づけない
        tags = {fact.tag for q in self.quarters for fact in q.inputs}
        if tags != {self.adopted_tag}:
            raise ValueError(
                f"TTM の由来タグが adopted_tag と一致しません: {sorted(tags)}"
            )
        # val は4四半期の合計であるはず。合計と無関係な val を持つ TTM を
        # 作らせない（作れてしまうと後続の分析が四半期の積み上げと矛盾する）
        quarters_sum = sum(q.val for q in self.quarters)
        if self.val != quarters_sum:
            raise ValueError(
                f"TTM の val が四半期の合計と一致しません: "
                f"val={self.val} 合計={quarters_sum}"
            )


@dataclass(frozen=True)
class BalanceValue:
    """残高（instant）1件。採用した1件の由来は `fact` が持つ。"""

    end: date
    val: int
    scale: int
    adopted_tag: str
    fact: AdoptedFact

    def __post_init__(self) -> None:
        check_val(self.val)
        check_scale(self.scale)
        # 由来と本体がずれた残高を作らせない（fact は採用した1件そのもの）
        if (self.fact.tag, self.fact.end) != (self.adopted_tag, self.end):
            raise ValueError("BalanceValue と fact の tag / end が一致しません")
        # 残高は instant（時点の値）。方式B では start が常に None なので
        # qtrs で判別する（設計 6-0節）。⚠ `AdoptedFact.qtrs` は由来側の
        # フィールドで省略可のままなので、省略された由来は従来どおり start で見る
        if self.fact.qtrs is not None:
            if self.fact.qtrs != 0:
                raise ValueError(
                    "BalanceValue の fact は instant（qtrs が 0）にしてください"
                )
        elif self.fact.start is not None:
            raise ValueError("BalanceValue の fact は instant（start が None）にしてください")
