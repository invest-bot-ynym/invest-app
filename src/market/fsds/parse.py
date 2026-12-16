"""FSDS の `num.txt` / `sub.txt` を行単位でパースする。

設計は `docs/specs/2026-09-19-fsds-import-design.md`
（3-1〜3-4節・4-2節・6-2節・7-3節）が正本。

⚠ **どちらもタブ区切り**。列位置ではなく**ヘッダ名で引く**（3-1節）。
⚠ **呼び出し側はファイルを `encoding="utf-8"` で開くこと**（既定の CP932 で読ませない）。
`io.TextIOWrapper` を使うときは `newline=""` も渡す。

⚠ **1行の異常でバッチ全体を落とさない**（7-3節）。行単位で捨て、
捨てた理由の内訳を `ParseResult.dropped` に積む
（**採用行だけを返すと「捨てたことが誰にも見えない」**）。
"""

from __future__ import annotations

import csv
import io
import logging
import zipfile
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from src.market.fsds.acceptance import parse_accepted_et
from src.market.fsds.rows import FsdsFact, RowDropReason, accepts_uom, target_unit_of
from src.market.fsds.value_norm import ValueDropReason, normalize_value

logger = logging.getLogger(__name__)

_DELIMITER = "\t"
# num.txt.ddate / sub.txt.period の形式（設計書 3-2節）
_DATE_FORMAT = "%Y%m%d"
# 条件3（設計書 4-2節）。⚠ 年は問わないので接頭辞で見る
_US_GAAP_PREFIX = "us-gaap/"
# 6-2節。0 は時点残高、1〜4 が期間。それ以外は明示的に捨てる
_MIN_QTRS = 0
_MAX_QTRS = 4


@dataclass(frozen=True)
class Submission:
    """`sub.txt` の1行のうち使う列（設計書 3-3節）。"""

    adsh: str
    cik: int
    form: str
    period: date | None
    fy: int | None          # ⚠ filing_fy として運ぶ。行の年度ではない
    fp: str | None          # ⚠ filing_fp として運ぶ
    fye: str | None         # MMDD。⚠ グリッドの材料（12-7-2節）
    accepted: datetime | None   # naive UTC（T2 が変換したもの）


@dataclass
class ParseResult:
    """採用行と、捨てた件数の内訳。

    ⚠ 採用した行だけ返さない（設計書 7-3節「捨てたことが誰にも見えない」）。
    """

    facts: list[FsdsFact] = field(default_factory=list)
    dropped: dict[RowDropReason, int] = field(default_factory=dict)
    # 理由 × タグの内訳（計画 B-4a の E3。基準 JSON の `reason|tag|quarter` と粒度を揃える）。
    # ⚠ タグは対象タグなら実名、それ以外と `UNPARSABLE_ROW` は `"*"`
    # （企業独自タグの実名を積むと鍵が際限なく増える）。値の合計は `dropped` と一致する
    dropped_by_tag: dict[tuple[RowDropReason, str], int] = field(default_factory=dict)


#: 対象外タグ・解析できない行のタグとして積む値（計画 B-4a の E3）。
_OTHER_TAG = "*"


def _record_drop(result: ParseResult, reason: RowDropReason, tag: str) -> None:
    """`dropped` と `dropped_by_tag` へ同時に積む（片方だけ積む経路を作らない）。"""
    result.dropped[reason] = result.dropped.get(reason, 0) + 1
    key = (reason, tag)
    result.dropped_by_tag[key] = result.dropped_by_tag.get(key, 0) + 1


def _drop_tag(row: Mapping[str, str | None]) -> str:
    """`dropped_by_tag` に積むタグ。us-gaap の対象タグなら実名、それ以外は `"*"`。

    ⚠ 指標辞書に載っていても us-gaap 以外のタグ（dei の
    `EntityCommonStockSharesOutstanding`）は `"*"` にする。条件3で必ず捨てられ
    FSDS からは採用し得ないので、基準 JSON の `rules.target_tags`（us-gaap の21件）と
    粒度を揃える（2026-09-23 裁定。揃えないと実データで初回の照合が必ず落ちる）。
    """
    tag = _column(row, "tag")
    target = target_unit_of(tag)
    return tag if target is not None and target[0] == "us-gaap" else _OTHER_TAG


def _without_bom(lines: Iterable[str]) -> Iterator[str]:
    """先頭行の BOM を落とす。

    ⚠ BOM が残るとヘッダの最初の列名が `﻿adsh` になり、`_column` が
    `adsh` を引けなくなる。その結果 `sub.txt` は全件無視され、`num.txt` は
    全件 `NO_SUBMISSION` になって**取り込みが黙って空になる**
    （2026-09-21 の Full Review で指摘・実測で確認）。
    ⚠ 呼び出し側の `encoding` 指定に頼らない。黙って0件になる経路を
    既定にしない（計画 T5-3 の教訓と同型）。
    """
    first = True
    for line in lines:
        if first:
            first = False
            yield line.lstrip("﻿")
        else:
            yield line


def parse_submissions(lines: Iterable[str]) -> dict[str, Submission]:
    """`sub.txt` を adsh → Submission のマップへ。1行目はヘッダ。"""
    submissions: dict[str, Submission] = {}
    for row in _rows(lines):
        if row is None:
            # csv が解析できなかった行。⚠ sub.txt 側は内訳を返す型を持たない
            # ので、警告に残して1行だけ捨てる（バッチは落とさない）
            logger.warning("sub.txt に解析できない行があるので捨てる")
            continue
        adsh = _column(row, "adsh")
        if not adsh:
            continue
        cik = _as_int(_column(row, "cik"))
        if cik is None:
            # cik が無いと fact を作れない。⚠ 例外にせず1行の破棄にとどめる
            logger.warning("sub.txt の cik が読めないので捨てる: adsh=%s", adsh)
            continue
        submissions[adsh] = Submission(
            adsh=adsh,
            cik=cik,
            form=_column(row, "form"),
            period=_as_date(_column(row, "period")),
            fy=_as_int(_column(row, "fy")),
            fp=_column(row, "fp") or None,
            fye=_column(row, "fye") or None,
            # ⚠ ET → naive UTC。決め打ちのオフセットを書かない（設計書 5-2節）
            accepted=parse_accepted_et(_column(row, "accepted")),
        )
    return submissions


def _rows(lines: Iterable[str]) -> Iterator[Mapping[str, str | None] | None]:
    """タブ区切りの行を1件ずつ返す。解析できない行は `None` を返す。

    ⚠ `csv.DictReader` の `__next__` は壊れた行で `csv.Error` を投げる
    （引用符の不整合・`field_size_limit` 超過など）。そのまま `for` で
    回すと**例外が呼び出し元の外まで伝播し、正常行ごとバッチが落ちる**
    （2026-09-21 の Full Review で指摘・実測で確認）。設計書 7-3節の
    「バッチ全体を落とさない。行単位で捨てる」に反するので、ここで受ける。
    """
    reader = csv.DictReader(_without_bom(lines), delimiter=_DELIMITER)
    while True:
        try:
            yield next(reader)
        except StopIteration:
            return
        except csv.Error:
            yield None


def parse_num(
    lines: Iterable[str], submissions: Mapping[str, Submission]
) -> ParseResult:
    """`num.txt` を 4-2節の4条件と 6-2節で絞り、`FsdsFact` を作る。

    ⚠ `submissions` に無い `adsh` の行は落とす（設計書 4-2節の実測では0件）。
    ⚠ バッチ全体を落とさない。行単位で捨て、内訳を `dropped` に積む。
    """
    result = ParseResult()
    # ⚠ 絞り込み後の一意性（設計書 13-1節の完了条件2）を、実データの性質に
    # 頼らず取り込み側で保証する。重複は例外にせず1行の破棄として記録する
    seen: set[tuple[str, str, date, int]] = set()
    for row in _rows(lines):
        if row is None:
            _record_drop(result, RowDropReason.UNPARSABLE_ROW, _OTHER_TAG)
            continue
        outcome = _parse_row(row, submissions)
        if not isinstance(outcome, FsdsFact):
            _record_drop(result, outcome, _drop_tag(row))
            continue
        key = (outcome.adsh, outcome.tag, outcome.end, outcome.qtrs)
        if key in seen:
            _record_drop(result, RowDropReason.DUPLICATE_KEY, _drop_tag(row))
            continue
        seen.add(key)
        result.facts.append(outcome)
    return result


def parse_zip(zip_path: Path) -> tuple[dict[str, Submission], ParseResult]:
    """FSDS の zip から `sub.txt` と `num.txt` を**展開せずに**読む（計画 B-3 の D2）。

    ⚠ 中身をディスクへ書き出さない。zip の中のメンバーを1行ずつストリームで読む。
    ⚠ `encoding="utf-8"` と `newline=""` を明示する（モジュール冒頭の注意。
    既定の CP932 で読ませない・改行の変換を挟ませない）。
    ⚠ `errors="replace"` にする。不正なバイト列1つでバッチ全体を落とさない（7-3節）。
    """
    with zipfile.ZipFile(zip_path) as archive:
        with archive.open("sub.txt") as raw:
            submissions = parse_submissions(
                io.TextIOWrapper(raw, encoding="utf-8", errors="replace", newline="")
            )
        with archive.open("num.txt") as raw:
            result = parse_num(
                io.TextIOWrapper(raw, encoding="utf-8", errors="replace", newline=""),
                submissions,
            )
    return submissions, result


def _parse_row(
    row: Mapping[str, str | None], submissions: Mapping[str, Submission]
) -> FsdsFact | RowDropReason:
    """1行を `FsdsFact` か棄却理由へ。

    ⚠ **判定の順序そのものが仕様**（計画書 `docs/plans/2026-09-20-b1-period-contract.md`
    の D7。2026-09-21 の裁定）。**最初に該当した理由だけを計上する。**
    順序を変えると `dropped` の内訳が実装依存になり、7-3節が要求する
    「捨てた件数の内訳」が意味を持たなくなる。

    `submissions` に `adsh` が無い行（`NO_SUBMISSION`）は、行の内容の検査を
    すべて通った後に当てる（D11。2026-09-21 の裁定）。
    """
    # 1: 条件1（`segments` が空）
    if _column(row, "segments"):
        return RowDropReason.HAS_SEGMENTS

    # 2: 条件2（`coreg` が空）。⚠ 12四半期の実データでは単独で効く行は0件だが、
    # 将来現れうるので外さない（設計書 4-1節・計画書 D8）
    if _column(row, "coreg"):
        return RowDropReason.HAS_COREG

    # 3: 条件3（`version` が `us-gaap/`）。⚠ 指標辞書に在るタグでも、
    # ifrs / dei / 企業独自タグはここで落とす（設計書 6-4節）
    version = _column(row, "version")
    if not version.startswith(_US_GAAP_PREFIX):
        return RowDropReason.NOT_US_GAAP

    # 4: 指標辞書に無いタグ。⚠ 条件4 は辞書の `unit` との一致判定なので、
    # 辞書引きがその前提になる
    tag = _column(row, "tag")
    resolved = target_unit_of(tag)
    if resolved is None:
        return RowDropReason.NOT_TARGET_TAG
    _taxonomy, unit = resolved

    # 5: 条件4（`uom` が指標辞書の `unit` と一致。EPS だけ `USD` を許可）
    if not accepts_uom(tag, _column(row, "uom")):
        return RowDropReason.UNIT_MISMATCH

    # 6: 6-2節（`qtrs` は 0〜4 だけ）
    qtrs = _as_int(_column(row, "qtrs"))
    if qtrs is None or not _MIN_QTRS <= qtrs <= _MAX_QTRS:
        return RowDropReason.BAD_QTRS

    # 7: `ddate`（期間の正本 `(end, qtrs)` の片側。設計書 6-0節）
    end = _as_date(_column(row, "ddate"))
    if end is None:
        return RowDropReason.BAD_DDATE

    # 8・9: `value` を `(val, scale)` へ（設計書 7-3節）。
    # ⚠ 空は「値なし」であって 0 ではない（4-4節②）
    normalized = normalize_value(_column(row, "value"))
    if isinstance(normalized, ValueDropReason):
        if normalized is ValueDropReason.EMPTY:
            return RowDropReason.VALUE_EMPTY
        return RowDropReason.VALUE_INVALID
    val, scale = normalized

    adsh = _column(row, "adsh")
    # 10: `sub.txt` に無い `adsh`（設計書 4-2節の実測では0件）。
    # ⚠ 0件であることを `dropped` で示せることに意味がある
    submission = submissions.get(adsh)
    if submission is None:
        return RowDropReason.NO_SUBMISSION

    return FsdsFact(
        adsh=adsh,
        cik=submission.cik,
        # 条件3 を通った行だけなので `us-gaap` になる（設計書 3-4節）
        taxonomy=version.split("/", 1)[0],
        tag=tag,
        # ⚠ `num.txt.uom` ではなく指標辞書の `unit`（設計書 4-2節「保存前の単位正規化」）。
        # 取り違えると EPS が1件も引けなくなる
        unit=unit,
        end=end,
        qtrs=qtrs,
        val=val,
        scale=scale,
        # ⚠ 提出の年度・期であって、行の年度・期ではない（設計書 3-4節・6-1節）
        filing_fy=submission.fy,
        filing_fp=submission.fp,
    )


def _column(row: Mapping[str, str | None], name: str) -> str:
    """列を前後の空白を落として取り出す。列そのものが無い行では空文字。

    ⚠ 列が足りない行で `KeyError` を出さない（7-3節「バッチ全体を落とさない」）。
    """
    value = row.get(name)
    if value is None:
        return ""
    return value.strip()


def _as_int(text: str) -> int | None:
    """整数として読めなければ `None`（空文字を含む）。"""
    try:
        return int(text)
    except ValueError:
        return None


def _as_date(text: str) -> date | None:
    """`YYYYMMDD` として読めなければ `None`。"""
    try:
        return datetime.strptime(text, _DATE_FORMAT).date()
    except ValueError:
        return None
