"""FSDS の `num.txt` 1行から採用行 (`FsdsFact`) を作る型と単位の判定。

設計書 `docs/specs/2026-09-19-fsds-import-design.md` 4-2節・6-2節を参照。

指標辞書の正本は `src/market/metric_items.py` の `TARGET_ITEMS`
（4-2節「指標辞書に載っていない取り込み対象タグが、いま3件ある」の規則で、
条件4と保存前の単位正規化が参照する `unit` の正本は `SPECS` ではなく
`TARGET_ITEMS` とする）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import Enum

from src.market.metric_items import TARGET_ITEMS

# tag → (taxonomy, unit) の索引。モジュール読み込み時に1回だけ組む
# （200万行を流すので行ごとの線形探索にしない）
_TARGET_UNIT_BY_TAG: dict[str, tuple[str, str]] = {
    item.tag: (item.taxonomy, item.unit) for item in TARGET_ITEMS
}

# EPS 系（指標辞書の unit が USD/shares のもの）。タグ名のハードコードではなく
# 辞書の unit で判定する（4-2節「タグ名のハードコードで書かない」）
_EPS_LIKE_TAGS: frozenset[str] = frozenset(
    item.tag for item in TARGET_ITEMS if item.unit == "USD/shares"
)


@dataclass(frozen=True)
class FsdsFact:
    """FSDS の `num.txt` 1行から作った採用行。

    ⚠ 期間の正本は `(end, qtrs)`（設計書 6-0節）。`start` は持たない。
    ⚠ `unit` は `num.txt.uom` ではなく、採った指標辞書エントリの `unit`
    （設計書 4-2節「保存前の単位正規化」）。
    ⚠ `filing_fy` / `filing_fp` は `sub.txt` 由来で、行自身の年度ではない
    （設計書 3-4節・6-1節）。行自身の `fy` / `fp` は 12-7-5節の規則で別に導く。
    """

    adsh: str
    cik: int
    taxonomy: str
    tag: str
    unit: str
    end: date          # num.txt.ddate
    qtrs: int          # 0..4
    val: int
    scale: int
    filing_fy: int | None = None
    filing_fp: str | None = None


class RowDropReason(Enum):
    """`num.txt` の1行を捨てた理由。⚠ 件数と内訳を必ず報告する（7-3節）。"""

    HAS_SEGMENTS = "has_segments"       # 条件1
    HAS_COREG = "has_coreg"             # 条件2
    NOT_US_GAAP = "not_us_gaap"         # 条件3
    UNIT_MISMATCH = "unit_mismatch"     # 条件4
    NOT_TARGET_TAG = "not_target_tag"   # 指標辞書に無いタグ
    BAD_QTRS = "bad_qtrs"               # 6-2節（0..4 以外・解析不能）
    BAD_DDATE = "bad_ddate"             # ddate が日付として解析できない
    VALUE_EMPTY = "value_empty"         # 4-4節②
    VALUE_INVALID = "value_invalid"     # 7-3節で捨てた（詳細は value_norm 側）
    # sub.txt に adsh が無く cik を引けない行。
    # ⚠ 実データでは0件（設計書 4-2節の実測）。
    # 0件であることを dropped で示せることに意味がある（ログだけだと
    # 「捨てたことが誰にも見えない」＝7-3節が禁じた状態になる）
    NO_SUBMISSION = "no_submission"
    # 絞り込み後に (adsh, tag, ddate, qtrs) が重複した行（設計書 13-1節の
    # 完了条件2）。⚠ 2026-09-21 の Full Review で「検査していない」と指摘され、
    # 実測でも parse 側は素通りだった。B-2 で張る一意制約に当たって
    # バッチごと落ちるのを防ぐため、行単位の破棄として記録する
    DUPLICATE_KEY = "duplicate_key"
    # csv モジュール自身が解析できなかった行（引用符の不整合・巨大フィールド等）。
    # ⚠ 捕まえないと例外が parse_num の外へ出て、正常行ごとバッチが落ちる
    # （2026-09-21 の Full Review で指摘・実測で確認）
    UNPARSABLE_ROW = "unparsable_row"


def target_unit_of(tag: str) -> tuple[str, str] | None:
    """指標辞書での `(taxonomy, unit)`。無いタグは `None`。"""
    return _TARGET_UNIT_BY_TAG.get(tag)


def accepts_uom(tag: str, uom: str) -> bool:
    """条件4。指標辞書の `unit` と一致するか。
    ⚠ EPS 系だけは `uom == "USD"` も許可する（設計書 4-2節 条件4）。
    """
    resolved = target_unit_of(tag)
    if resolved is None:
        return False
    _taxonomy, unit = resolved
    if uom == unit:
        return True
    return tag in _EPS_LIKE_TAGS and uom == "USD"
