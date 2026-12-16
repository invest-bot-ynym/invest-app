"""Point-in-time の判定（設計 4-1-5章・4-1-5-1章）。

呼び出し側の約束: candidates は「同一企業・同一指標・同一会計期間・
同一タグ・同一 unit」の候補だけを渡す（タグをまたいだ比較はしない）。

- 時系列判定の正本は acceptance_datetime（filing_date ではない）
- 対象 form は 10-K / 10-K/A / 10-Q / 10-Q/A に限定（d）
- acceptance が完全一致する複数 accession は accn の大小で推測しない（e）
- 同一提出内で値が複数残るなら採用しない（e）
- 判定不能は selection_status として区別して保存し、評価側へは
  `? データ不足` として渡す（f。`算出対象外` にしない）
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum
from math import gcd

from src.scoring.values import Missing, MissingKind

ALLOWED_FORMS = frozenset({"10-K", "10-K/A", "10-Q", "10-Q/A"})


@dataclass(frozen=True)
class CandidateFact:
    """選択の入力1件。acceptance は naive UTC（None＝提出メタ不明）。

    qtrs は報告者が申告した期間数（`0` が時点残高・`1` が四半期単独。
    設計 6-3節）。方式B（FSDS）には開始日が無く start が常に None なので、
    期間の判別は qtrs が担う（設計 6-0節）。
    ⚠ **B-2 で必須にした**（省略できると、期間を判別できない行が
    そのまま期間処理へ流れる）。方式A の行は取り込み側で実期間から導いていた
    （方式A の取り込み経路は B-5 で撤去した）。
    """

    tag: str
    unit: str
    start: date | None
    end: date
    val: int
    scale: int
    accn: str
    qtrs: int
    fy: int | None = None
    fp: str | None = None
    filing_fy: int | None = None
    filing_fp: str | None = None
    frame: str | None = None
    form: str | None = None
    acceptance: datetime | None = None

    def __post_init__(self) -> None:
        # naive UTC を入口で守る。aware のまま来ると select_fact の
        # `c.acceptance <= as_of`（as_of は naive）が TypeError になり、
        # 「候補が無い」ではなく取り込み全体が落ちる（2026-09-01 pl）
        if self.acceptance is not None and self.acceptance.tzinfo is not None:
            raise ValueError("acceptance は naive UTC にしてください")


class SelectionStatus(Enum):
    """選択段階の状態。要確認一覧はこの値で分ける（設計 4-1-5-1章 f）。"""

    SELECTED = "selected"
    NO_CANDIDATE = "no_candidate"
    # ? 提出順序判定不能（acceptance 完全一致の複数 accession）
    ORDER_UNDETERMINABLE = "order_undeterminable"
    # ? 提出内fact判定不能（同一提出内で値が複数）
    INTRA_SUBMISSION_UNDETERMINABLE = "intra_submission_undeterminable"


@dataclass(frozen=True)
class Selection:
    status: SelectionStatus
    fact: CandidateFact | None = None

    def __post_init__(self) -> None:
        # SELECTED は fact 必須、非 SELECTED は fact 無し。
        # 呼び出し側の組み立てミスを生成時点で止める（2026-09-01 pl）
        if (self.status is SelectionStatus.SELECTED) != (self.fact is not None):
            raise ValueError(f"status と fact が対応していません: {self.status}")

    def to_missing(self) -> Missing:
        """非採用状態専用の、評価側への写像（Datum 契約設計 2節）。

        - 候補が無い（NO_CANDIDATE）→ DATA_INSUFFICIENT（data_missing）
        - 候補はあったが一意化できない → UNDETERMINABLE（undetermined）

        表示はどちらも `? データ不足`（表示規則は 3b-5 の管轄で不変）。
        detail の status 値は境界レコードが selection_status 列を復元する材料。
        `SELECTED` で呼ぶのは呼び出し側の誤り（値があるのに Missing を作る）
        なので ValueError にする。
        """
        if self.status is SelectionStatus.SELECTED:
            raise ValueError("SELECTED に to_missing は使えません（値がある）")
        if self.status is SelectionStatus.NO_CANDIDATE:
            return Missing(MissingKind.DATA_INSUFFICIENT, self.status.value)
        return Missing(MissingKind.UNDETERMINABLE, self.status.value)


def _stable_key(
    c: CandidateFact,
) -> tuple[bool, date, date, int, bool, int, bool, str, bool, str]:
    """由来の再現性を守るための安定キー（start, end, qtrs, fy, fp, frame の全順序）。

    None を含むと比較できないため、まず「None かどうか」を先に置き、
    実値は None 同士・非 None 同士でしか比較されないようにする
    （accn はここに含めない。手前の accns 絞り込みで既に1つに定まっている）。

    ⚠ **`qtrs` は B-2 の T8-② で必須（`int`）になったので番兵を外した。**
    以前は `qtrs is None` を先に置いていたが、常に `False` になる。
    ⚠ **この死んだ条件は mypy の `--warn-unreachable` では出なかった**
    （到達不能解析が見るのは**文**で、タプルの**要素**として書かれた
    常に偽の条件は素通りする）。
    ⚠ **`start` はキーに残す。** これは「`start` の有無で振る舞いを変える」
    二本立てではなく、並べ替えを決定的にするための全順序の一部である。
    フィールド自体の撤去は B-3（frames 経路の撤去）で行う。
    """
    return (
        c.start is None,
        c.start or date.min,
        c.end,
        c.qtrs,
        c.fy is None,
        c.fy if c.fy is not None else 0,
        c.fp is None,
        c.fp or "",
        c.frame is None,
        c.frame or "",
    )


def select_fact(
    candidates: Sequence[CandidateFact], *, as_of: datetime
) -> Selection:
    """現在分析／過去再現に共通の選択。as_of までに受理された候補だけを見る。"""
    if as_of.tzinfo is not None:
        # naive UTC を入口で守る。aware のまま来ると usable の絞り込みで
        # `c.acceptance <= as_of` が TypeError になり、候補が無いときだけ
        # 何も起きない（データ依存で失敗有無が変わる）ため先に弾く。
        raise ValueError("as_of は naive UTC にしてください")

    usable = [
        c
        for c in candidates
        if c.form in ALLOWED_FORMS
        and c.acceptance is not None
        and c.acceptance <= as_of
    ]
    if not usable:
        return Selection(SelectionStatus.NO_CANDIDATE)

    # usable は acceptance is not None で既に絞っているが、内包表記の条件では
    # 要素の属性型が絞られないため c.acceptance は `datetime | None` のまま。
    # ここは型の境界なので Python 側でも明示する（⚠ 実行時の挙動は変わらない。
    # usable の全要素が条件を満たすので、この絞り込みで件数は減らない）
    latest = max(c.acceptance for c in usable if c.acceptance is not None)
    winners = [c for c in usable if c.acceptance == latest]
    accns = {c.accn for c in winners}
    if len(accns) > 1:
        # accession 番号の大小で推測しない（e）
        return Selection(SelectionStatus.ORDER_UNDETERMINABLE)

    # 同一提出内の絞り込み（e）: start / end / qtrs / fy / fp / frame まで含めて
    # 候補を識別する。方式B（FSDS 取り込み）では dimension の有無を保証する
    # 経路が取り込み層（設計書 4-2節の絞り込み4条件）へ移っており、この関数は
    # その保証を前提に受け取るだけで、ここでは検証しない。
    # 識別子が違っても値が同じなら1件に畳める。値が複数残るなら、
    # 機械的に一意化できないので採用しない
    #
    # ⚠ 比較は**実額**で行う（計画 D16。2026-09-21 の Full Review で指摘・
    # 実測で確認）。`(val, scale)` の生値で比べると、方式B のように行ごとに
    # `scale` が変わるデータでは、実額が等しい `120/100` と `12/10` が別値と
    # 判定され、一意化不能として**有効な候補を捨てる**。
    # 既約化した `(val // g, scale // g)` をキーにする（`scale` は正なので
    # 符号の扱いを分けなくてよい。`check_scale` が正を保証している）。
    by_key: dict[
        tuple[date | None, date, int | None, int | None, str | None, str | None],
        set[tuple[int, int]],
    ] = {}
    for c in winners:
        key = (c.start, c.end, c.qtrs, c.fy, c.fp, c.frame)
        g = gcd(abs(c.val), c.scale) or 1
        by_key.setdefault(key, set()).add((c.val // g, c.scale // g))
    values = {v for vals in by_key.values() for v in vals}
    if len(values) > 1:
        return Selection(SelectionStatus.INTRA_SUBMISSION_UNDETERMINABLE)

    # 値は1つに畳めている（決定的）が、winners[0] は入力順に依存するため
    # 由来（provenance）として記録される fact が実行のたびに変わりうる。
    # 安定キーで並べ替え、先頭を採用する（値は変わらない）。
    selected = min(winners, key=_stable_key)
    return Selection(SelectionStatus.SELECTED, selected)
