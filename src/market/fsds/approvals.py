"""照合の不一致の個別承認（計画 B-4b の F7・Task 6）。

計画 `docs/plans/2026-09-23-b4b-rerun-gate.md` の F7。

- 承認ファイルは1行1件の JSON `{"kind", "key", "reason", "evidence"}`。
  **全行を先に検証してから**まとめて追記する（1行でも不正なら何も書かない）。
- 記録は `<cache_dir>/gate/approvals.jsonl` への**追記だけ**（削除・上書きしない）。
  1行ずつ `flush` と `os.fsync` を行う。
- 承認は mismatch の正規形の SHA-256（`gate.mismatch_sha256`）で束ねる。
  ⚠ **run_id が変わっても、内容が同じ不一致だけが解決済みになる**（値が違えば別物）。
- ⚠ 承認できる種類は `gate.APPROVABLE_KINDS` だけ。それ以外は承認ファイルに書いても拒否し、
  `resolved` でも常に未解決として返す。
"""

from __future__ import annotations

import json
import os
from dataclasses import fields
from datetime import datetime, timedelta
from pathlib import Path

from src.market.fsds.gate import APPROVABLE_KINDS, GateMismatch, mismatch_sha256

# 承認ファイルの1行が持つ項目（これ以外の項目は受け付けない）
_REQUEST_FIELDS: frozenset[str] = frozenset({"kind", "key", "reason", "evidence"})
_MISMATCH_FIELDS: frozenset[str] = frozenset(f.name for f in fields(GateMismatch))


class ApprovalError(Exception):
    """承認を受け付けない・承認記録を読めない（⚠ 何も書かずに止める）。"""


def approvals_path(cache_dir: Path) -> Path:
    """承認記録の置き場（`<cache_dir>/gate/approvals.jsonl`）。"""
    return cache_dir / "gate" / "approvals.jsonl"


def _mismatches_path(cache_dir: Path, run_id: str) -> Path:
    """run の不一致の置き場。run_id がパスを抜け出す形なら拒否する。"""
    if not run_id or run_id in {".", ".."} or Path(run_id).name != run_id:
        raise ApprovalError(f"run_id の形が不正です: {run_id!r}")
    return cache_dir / "gate" / run_id / "mismatches.jsonl"


def _read_lines(path: Path, what: str) -> list[tuple[int, str]]:
    """空行を除いた (行番号, 本文) の列。読めなければ ApprovalError。"""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ApprovalError(f"{what}を読めません: {path}（{exc}）") from exc
    return [(no, line) for no, line in enumerate(text.splitlines(), start=1) if line.strip()]


def _load_json_object(line: str, where: str) -> dict[str, object]:
    try:
        doc = json.loads(line)
    except ValueError as exc:
        raise ApprovalError(f"{where}: JSON として読めません（{exc}）") from exc
    if not isinstance(doc, dict):
        raise ApprovalError(f"{where}: JSON のオブジェクトではありません")
    return doc


def _load_mismatches(cache_dir: Path, run_id: str) -> list[GateMismatch]:
    """run の `mismatches.jsonl` を GateMismatch へ戻す。無い・壊れていれば ApprovalError。"""
    path = _mismatches_path(cache_dir, run_id)
    if not path.is_file():
        raise ApprovalError(f"run {run_id} の mismatches.jsonl がありません: {path}")
    out: list[GateMismatch] = []
    for no, line in _read_lines(path, "mismatches.jsonl "):
        where = f"{path}:{no}"
        doc = _load_json_object(line, where)
        if set(doc) != _MISMATCH_FIELDS or not all(isinstance(v, str) for v in doc.values()):
            raise ApprovalError(f"{where}: GateMismatch の形ではありません")
        out.append(GateMismatch(**{k: str(v) for k, v in doc.items()}))
    return out


def _nonempty_text(doc: dict[str, object], name: str, where: str) -> str:
    value = doc.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ApprovalError(f"{where}: {name} が空か文字列ではありません")
    return value


def approve(
    cache_dir: Path, run_id: str, approvals_file: Path, *, now: datetime, user: str
) -> int:
    """F7 の検証をすべて通したら追記し、件数を返す。1行でも不正なら ApprovalError で何も書かない。

    検証（1行ごと）: JSON のオブジェクト・項目がちょうど `kind, key, reason, evidence`・
    `kind` が承認できる種類・`(kind, key)` がその run の `mismatches.jsonl` にちょうど1件・
    `reason` と `evidence` が空でない。⚠ 承認ファイル内で同じ `(kind, key)` が2回出ても拒否する。
    ⚠ `now` は aware な UTC を要求する（naive・UTC 以外は ValueError）。
    """
    if now.tzinfo is None or now.utcoffset() != timedelta(0):
        raise ValueError("now は aware な UTC の日時にしてください")
    mismatches = _load_mismatches(cache_dir, run_id)

    records: list[dict[str, object]] = []
    seen: set[tuple[str, str]] = set()
    for no, line in _read_lines(approvals_file, "承認ファイル"):
        where = f"{approvals_file}:{no}"
        doc = _load_json_object(line, where)
        if set(doc) != _REQUEST_FIELDS:
            raise ApprovalError(
                f"{where}: 項目は kind, key, reason, evidence の4つにしてください"
                f"（実際: {sorted(doc)}）"
            )
        kind = _nonempty_text(doc, "kind", where)
        key = _nonempty_text(doc, "key", where)
        reason = _nonempty_text(doc, "reason", where)
        evidence = _nonempty_text(doc, "evidence", where)
        if kind not in APPROVABLE_KINDS:
            raise ApprovalError(f"{where}: kind={kind!r} は承認できる種類ではありません")
        if (kind, key) in seen:
            raise ApprovalError(f"{where}: ({kind}, {key}) が承認ファイルに2回あります")
        seen.add((kind, key))
        hits = [m for m in mismatches if m.kind == kind and m.key == key]
        if len(hits) != 1:
            raise ApprovalError(
                f"{where}: ({kind}, {key}) は run {run_id} の不一致に"
                f"ちょうど1件ではありません（{len(hits)} 件）"
            )
        records.append(
            {
                "approved_at": now.isoformat(),
                "user": user,
                "run_id": run_id,
                "kind": kind,
                "key": key,
                "reason": reason,
                "evidence": evidence,
                "mismatch_sha256": mismatch_sha256(hits[0]),
            }
        )
    if not records:
        raise ApprovalError(f"承認ファイルに承認が1件もありません: {approvals_file}")

    # ⚠ ここまでで全行の検証が済んでいる（ここから先は追記だけ）
    path = approvals_path(cache_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        for record in records:
            handle.write(json.dumps(record, sort_keys=True, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
    return len(records)


def resolved(
    cache_dir: Path, run_id: str, mismatches: list[GateMismatch]
) -> tuple[list[GateMismatch], int]:
    """(未解決, 解決件数)。承認できない kind は常に未解決。approvals.jsonl が読めなければ ApprovalError。

    `run_id` は承認を参照する run（`--approved-run`）。その run の承認記録にある
    `mismatch_sha256` と、今回の不一致の正規形の SHA-256 が一致すれば解決済み。
    ⚠ `approvals.jsonl` が無ければ承認は0件（全件未解決）。
    """
    path = approvals_path(cache_dir)
    approved: set[str] = set()
    if path.exists():
        for no, line in _read_lines(path, "approvals.jsonl "):
            where = f"{path}:{no}"
            doc = _load_json_object(line, where)
            rec_run = doc.get("run_id")
            rec_sha = doc.get("mismatch_sha256")
            if not isinstance(rec_run, str) or not isinstance(rec_sha, str):
                raise ApprovalError(f"{where}: run_id と mismatch_sha256 が文字列ではありません")
            if rec_run == run_id:
                approved.add(rec_sha)

    unresolved: list[GateMismatch] = []
    count = 0
    for m in mismatches:
        if m.kind in APPROVABLE_KINDS and mismatch_sha256(m) in approved:
            count += 1
        else:
            unresolved.append(m)
    return unresolved, count
