"""期間の検査（決算期末グリッドによる判定。設計 12-7-1章〜12-7-6章）。

FSDS には `start` が無く、`ddate` は月末へ丸められているので、判定は
**決算期末グリッド上の離散的な位置**で行う。`start` を使わず、`end`（FSDS の
`ddate`）と `qtrs` だけで判定する（日数の許容幅では判定しない）。

⚠ 用途ごとの判定:
- 四半期／通年: `is_quarter`（`qtrs == 1`）／`is_full_year`（`qtrs == 4`）
- 連続する四半期の境界: `is_consecutive_on_grid`（グリッド上で隣り合う **かつ** 89〜92日）
- 残高の日付一致: 許容差0日——ここには関数を置かない。
  「end の完全一致」を呼び出し側が == で書く（緩める余地を作らない）
- 前年 TTM との比較: `windows_comparable_on_grid`（両方の窓がグリッド上の連続4点）
- 期間項目どうしの比率（利益率・FCF Margin）で分子分母のTTM構成四半期を揃える:
  `quarters_aligned_by_qtrs`（`(end, qtrs)` の要素ごとの完全一致・許容差0）

名前の `..._on_grid` / `..._by_qtrs` は、旧 API（`start` を持つ期間を前提にした判定）と
並存していた時期に衝突を避けて付けたもの。
2026-09-23 B-6 で旧 API を削除した（B-2 で消す予定が残っていた）。
"""

import calendar
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime

# 12-7-3章の連続判定。⚠ グリッド判定と併用する（片方だけでは足りない）。
# 実測: `qtrs=1` の隣接する `ddate` の差は 89〜92日が 69.44%、
# 93〜120 / 124〜149 / 154〜180 は0件（12-7-1章）。
END_INTERVAL_MIN_DAYS = 89
END_INTERVAL_MAX_DAYS = 92

# 会計期の位置（グリッド上の番号）→ `fp` の名前（12-7-5章）。
_FP_BY_GRID_INDEX = {4: "FY", 3: "Q3", 2: "Q2", 1: "Q1"}


@dataclass(frozen=True)
class FyeSource:
    """`fye` を決めるための提出1件（設計 12-7-2章 (2)）。"""

    fye: str            # MMDD（月末へ丸められている）
    period: date        # その提出が対象とする期末（`sub.period`）
    accepted: datetime  # naive UTC（`sub.accepted`）

    def __post_init__(self) -> None:
        # naive UTC を入口で守る。aware のまま来ると select_fye の
        # `source.accepted <= as_of`（as_of は naive）が TypeError になり、
        # 「その行をグリッドに載せない」ではなく処理全体が落ちる
        # （`src/scoring/point_in_time.py` の `CandidateFact.__post_init__` と同じ扱い）。
        if self.accepted.tzinfo is not None:
            raise ValueError("accepted は naive UTC にしてください")


def grid_month(fye: str) -> int | None:
    """`fye`（MMDD）から月だけを取る。⚠ `DD` は使わない（設計 12-7-2章 (3) 1）。

    4桁の数字で、先頭2桁が 01〜12 でなければ `None`（同 (1)(A)）。

    ⚠ `DD` を使わない理由: `fye=0229` の企業が40社あり、非閏年には `ddate` が
    `0228` になる。「その月の末日」で作れば両方に当たる（同 (3)）。
    ⚠ `str.isdigit()` は全角数字や上付き数字も真になるので使わない。
    """
    if len(fye) != 4 or not all(c in "0123456789" for c in fye):
        return None
    month = int(fye[:2])
    if not 1 <= month <= 12:
        return None
    return month


def _month_end(year: int, month: int) -> date:
    """その月の末日。閏年の2月は 29日になる（設計 12-7-2章 (3)）。"""
    return date(year, month, calendar.monthrange(year, month)[1])


def _months_before_fye(row_end: date, *, fye_month: int) -> int:
    """`row_end` の月が年度末から何か月前か（0・3・6・9 以外はグリッド外）。"""
    return (fye_month - row_end.month) % 12


def is_on_grid(row_end: date, *, fye_month: int) -> bool:
    """`row_end` がグリッド点と完全一致するか（設計 12-7-2章 (1)(B)）。

    グリッド ＝ 各年の「その月」「3か月前」「6か月前」「9か月前」の各月の末日。
    ⚠ 日数の許容幅で判定しない（`ddate` もグリッドも月末なので一致か不一致しかない）。
    """
    return grid_index(row_end, fye_month=fye_month) is not None


def grid_index(row_end: date, *, fye_month: int) -> int | None:
    """グリッド点の位置。年度末＝4 / −3か月＝3 / −6か月＝2 / −9か月＝1。

    グリッドに載らなければ `None`（設計 12-7-5章の `fp` 導出に使う）。

    ⚠ `fye_month` が 1〜12 の外なら `ValueError`。「グリッドに載らない」のでは
    なく呼び出し側の誤りなので `None` で返さない（B-1 の D14 と同じ区別）。
    範囲外のまま剰余計算へ入れると、`fye_month=0` の 12月末が年度末（4）に
    見えるなど、グリッド上の点として誤認しうる。
    """
    if not 1 <= fye_month <= 12:
        raise ValueError(f"fye_month は 1〜12 にしてください: {fye_month}")
    offset = _months_before_fye(row_end, fye_month=fye_month)
    if offset % 3 != 0:
        return None
    if row_end != _month_end(row_end.year, row_end.month):
        return None
    return 4 - offset // 3


def opening_balance_end(quarter_end: date, *, fye_month: int) -> date:
    """期首残高の基準日（`quarter_end` の1つ前の決算期末グリッド点の `end`）。

    旧 `quarters[0].start - timedelta(days=1)`（期首の前日）の置き換え
    （設計 2026-09-19-fsds-import-design.md 6-0節）。`(end, qtrs)` の世界には
    `start` が無いので、決算期末グリッド上で3か月前へ戻った月末日を
    「期首の前日」とみなす。

    ⚠ TTM は4本しか四半期を持たないため、「1つ前の四半期」自体は TTM の中に
    無い。そのためグリッドから直接計算する（呼び出し元は TTM 最古四半期の
    `end` / `fye_month` を渡す）。
    ⚠ **「ちょうど91日前」のような日数検査はしない**（12-7節で決着済み。
    `ddate` 自体が月末へ丸められているので日数検査に意味が無い）。
    """
    if grid_index(quarter_end, fye_month=fye_month) is None:
        raise ValueError(
            f"quarter_endが決算期末グリッドに載っていません: "
            f"quarter_end={quarter_end} fye_month={fye_month}"
        )
    month = quarter_end.month - 3
    year = quarter_end.year
    if month <= 0:
        month += 12
        year -= 1
    return _month_end(year, month)


def is_consecutive_on_grid(
    prev_end: date, next_end: date, *, fye_month: int
) -> bool:
    """連続する四半期の境界とみなせるか（設計 12-7-3章の判定表）。

    ⚠ グリッド上で隣り合う2点であること **かつ** 89〜92日であること。
    ⚠ 両方を満たすときだけ連続とする（グリッド判定だけだと、グリッド外の行が
    近い日付にあるときに拾う）。
    ⚠ 年度末をまたぐ組（Q4 → 翌年度 Q1）も連続とする。TTM は年度の区切りと
    無関係（同章の `qtrs` の組み合わせの欄）。

    新旧の対応: 旧 `is_consecutive(prev_end, next_start)` の置き換え。
    ⚠ 引数が `next_start` から `next_end` へ変わっている（`start` が無いため）。
    """
    prev_index = grid_index(prev_end, fye_month=fye_month)
    next_index = grid_index(next_end, fye_month=fye_month)
    if prev_index is None or next_index is None:
        return False
    # グリッド上で隣り合うか（4 の次は翌年度の 1）。
    if (next_index - prev_index) % 4 != 1:
        return False
    interval = (next_end - prev_end).days
    return END_INTERVAL_MIN_DAYS <= interval <= END_INTERVAL_MAX_DAYS


def is_quarter(qtrs: int) -> bool:
    """`qtrs == 1`（旧 `is_quarter_length`。設計 12-7-6章）。"""
    return qtrs == 1


def is_full_year(qtrs: int) -> bool:
    """`qtrs == 4`（旧 `is_fy_length`。設計 12-7-6章）。"""
    return qtrs == 4


def _is_grid_window(window: Sequence[tuple[date, int]], *, fye_month: int) -> bool:
    """`(end, qtrs)` の列がグリッド上の連続4点か（設計 12-7-3章の TTM の条件）。"""
    if len(window) != 4:
        return False
    if not all(is_quarter(qtrs) for _, qtrs in window):
        return False
    return all(
        is_consecutive_on_grid(window[i][0], window[i + 1][0], fye_month=fye_month)
        for i in range(3)
    )


def windows_comparable_on_grid(
    a: Sequence[tuple[date, int]], b: Sequence[tuple[date, int]], *, fye_month: int
) -> bool:
    """両方の窓がグリッド上の連続4点なら比較可能（設計 12-7-6章）。

    旧 `windows_comparable(days_a, days_b)`（期間長の差3日以内）の置き換え。
    ⚠ 4点それぞれが `qtrs=1` であることも要求する（設計 12-7-3章の
    「TTM を組める条件」＝連続4点のそれぞれに `qtrs=1` の値が在ること）。
    """
    return _is_grid_window(a, fye_month=fye_month) and _is_grid_window(
        b, fye_month=fye_month
    )


def quarters_aligned_by_qtrs(
    a: Sequence[tuple[date, int]], b: Sequence[tuple[date, int]]
) -> bool:
    """`(end, qtrs)` のタプル列で要素ごとに完全一致（許容差0。設計 12-7-6章）。

    旧 `quarters_aligned`（`(start, end)` のタプル列）の置き換え。
    ⚠ 緩める余地を作らないため、ここでも許容差は置かない。

    ⚠ 引数をプリミティブなタプル列にしているのは、`QuarterValue`（provenance.py）と
    `FcfQuarter`（fcf.py）の要素型が違うため。Protocol による構造的型付けは
    mypy と Pyright で property の解釈が割れたので採らなかった（2026-09-15 監督裁定）。
    ⚠ 正本 4-1-11章「残高比率は分子と分母の四半期末をそろえる」は残高についての規則だが、
    カバレッジが項目ごとにバラつく（4-1-13章）という理由は期間項目にも当てはまるので、
    利益率・FCF Margin にも同じ規則を延長して当てる（2026-09-15 監督裁定）。
    遡りは正規化側の責務で、ここは不一致の検出だけを行う。
    （2026-09-23 B-6: 旧 API の削除で消えた裁定の理由をここへ移した）
    """
    if len(a) != len(b):
        return False
    return all(x == y for x, y in zip(a, b))


def select_fye(
    sources: Sequence[FyeSource], *, row_end: date, as_of: datetime
) -> str | None:
    """行ごとに使う `fye` を選ぶ（設計 12-7-2章 (2) の1〜3）。

    1. `accepted <= as_of`（Point-in-time を守る）
    2. その提出の `period` が `row_end` 以前
    3. 1・2 を満たすもののうち `accepted` が最も新しいもの

    ⚠ 1件も無ければ `None`（その行はグリッドに載せない＝同 (1)(A)）。
    ⚠ `fye` が4桁の数字でなく、先頭2桁が 01〜12 でなければ `None`。
    ⚠ 「`accepted` が最も新しい提出の `fye`」を全行へ当ててはいけない。
    当てると、決算期を変更した企業の変更前の年度まで新しい決算月のグリッドで
    分類し直すことになり、過去時点のスコアへ未来の提出情報が混入する
    （正本 4-1-5-1章の Point-in-time に反する）。
    """
    if as_of.tzinfo is not None:
        # naive UTC を入口で守る。aware のまま来ると `source.accepted <= as_of`
        # が TypeError になり、候補が無いときだけ何も起きない（データ依存で
        # 失敗有無が変わる）ため先に弾く（`select_fact` と同じ扱い）。
        raise ValueError("as_of は naive UTC にしてください")

    eligible = [
        source
        for source in sources
        if source.accepted <= as_of and source.period <= row_end
    ]
    if not eligible:
        return None
    newest = max(source.accepted for source in eligible)
    tied = [source for source in eligible if source.accepted == newest]
    # ⚠ `accepted` が同値で並び、しかも `fye` が食い違うときは選ばない（設計書に
    # 規定が無い）。⚠ 入力の並び順で結果が変わる実装にしない——同じデータを
    # 別の順で渡すと違う `fye` を採り、過去 run が再現しなくなる。
    # `select_fact` が「accession 番号の大小で推測しない」として判定不能を返すのと
    # 同じ扱いにする（`src/scoring/point_in_time.py`）。
    if len({source.fye for source in tied}) > 1:
        return None
    # ⚠ 選んだ提出の `fye` が不正なら、次に新しいものへ遡らずに `None` にする
    # （同 (1)(A) は「1〜3 を満たす提出の `fye`」を検査対象にしている）。
    fye = tied[0].fye
    if grid_month(fye) is None:
        return None
    return fye


def derive_fy_fp(
    row_end: date, *, qtrs: int, fye_month: int
) -> tuple[int, str] | None:
    """行自身の会計年度・会計期を導く（設計 12-7-5章）。

    - `fy` ＝ その行の `end` が載るグリッド点が属する会計年度の、年度末の暦年
    - `fp` ＝ 年度末から数えた位置（年度末＝`FY` / −3か月＝`Q3` /
      −6か月＝`Q2` / −9か月＝`Q1`）

    ⚠ `qtrs == 0`（時点値）に `fp` を付けない → `None` を返す
    ⚠ グリッドに載らない行にも付けない → `None`（推測で寄せない）
    ⚠ 暦年で代用しない。12月決算以外では同じ会計年度の四半期が暦年をまたぐ
      （例: 6月決算の `2025-09-30` は `fy=2026` / `fp=Q1`）
    ⚠ `sub.fy` / `sub.fp` を材料にしない（`filing_fy` / `filing_fp` は別物）
    """
    if qtrs == 0:
        return None
    index = grid_index(row_end, fye_month=fye_month)
    if index is None:
        return None
    # 年度末のグリッド点まで (4 − index) * 3 か月進めて、その暦年を採る。
    months = row_end.year * 12 + (row_end.month - 1) + (4 - index) * 3
    return months // 12, _FP_BY_GRID_INDEX[index]
