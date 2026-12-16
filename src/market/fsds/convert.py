"""FSDS の取り込み型を storage 層の型へ変換する。

計画 `docs/plans/2026-09-23-b4a-import-and-initial-swap.md` Task 2。
**DTO の変換だけ。DB を触らない。**
"""

from __future__ import annotations

from collections.abc import Iterable

from src.market.fsds.parse import Submission
from src.market.fsds.rows import FsdsFact
from src.storage.facts_repo import FactInput
from src.storage.submissions_repo import ParsedFiling


def to_parsed_filing(sub: Submission) -> ParsedFiling | None:
    """`Submission` を `ParsedFiling` へ。`accepted` が無ければ `None`。

    ⚠ `put_fsds_submission_metas` は `acceptance_datetime` が必須（naive UTC）
    なので、`accepted is None` の提出はここで弾く（呼び出し側が件数を数える）。
    ⚠ `filing_date` は常に `None`（`Submission` は `sub.txt.filed` を持たない。
    B-4a では持たない。計画 Task 2）。
    """
    if sub.accepted is None:
        return None
    return ParsedFiling(
        accn=sub.adsh,
        form=sub.form,
        filing_date=None,
        acceptance_datetime=sub.accepted,
        report_date=sub.period,
        is_amendment=sub.form.endswith("/A"),
        fye=sub.fye,
        filing_fy=sub.fy,
        filing_fp=sub.fp,
    )


def to_fact_input(fact: FsdsFact) -> FactInput:
    """`FsdsFact` を `FactInput` へ。

    ⚠ `filing_fy` / `filing_fp` は渡さない。提出の年度・期であって、
    行自身の年度ではない（設計書 3-4節）。`FactInput` にその列自体が無い。
    """
    return FactInput(
        cik=fact.cik,
        taxonomy=fact.taxonomy,
        tag=fact.tag,
        unit=fact.unit,
        end=fact.end,
        qtrs=fact.qtrs,
        val=fact.val,
        accn=fact.adsh,
        start=None,
        scale=fact.scale,
    )


def group_filings_by_cik(
    subs: Iterable[Submission],
) -> tuple[dict[int, tuple[ParsedFiling, ...]], int]:
    """提出を CIK ごとへまとめる。

    ⚠ `to_parsed_filing` が `None` を返した件数を2つ目の戻り値で返す
    （黙って捨てない）。CIK 内の順序は入力順を保つ。
    """
    by_cik: dict[int, list[ParsedFiling]] = {}
    dropped = 0
    for sub in subs:
        filing = to_parsed_filing(sub)
        if filing is None:
            dropped += 1
            continue
        by_cik.setdefault(sub.cik, []).append(filing)
    return {cik: tuple(filings) for cik, filings in by_cik.items()}, dropped
