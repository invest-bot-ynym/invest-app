"""2回目以降の取り込み（`scenario="rerun"`）に固有の処理（計画 B-4b の Task 5）。

計画 `docs/plans/2026-09-23-b4b-rerun-gate.md` の F2・F4・F5・F8。
`import_run.py` の手順1・7・8 から呼ぶ部品だけを置く（手順の流れ・停止・記録は
`import_run.py` が持つ）。

- 手順1: 前回の committed 行から、前回の次回用基準（id を本文から再計算して照合）と
  前回のキー台帳（四半期が前回窓と一致すること）を読み、今回の `--baseline`
  （新規四半期だけの counts-only 基準）の要否を判定する（`load_rerun_context`）。
- 手順8: セル単位（`compare_rerun`）・キー単位（`diff_overlap`）・被覆率
  （`compare_coverage`）・代表ファクトの不一致をまとめる（`rerun_mismatches`）。
- 手順8 の終わり: 次回用基準の本文を作る（`next_baseline_doc`）。

⚠ 拒否（取り違えの防止。本番に触る前に止める）は `RerunRefused` で返し、
`import_run.py` が `refused` に変える。記録・基準・台帳が壊れている場合は
`WindowRecordError` / `BaselineError` / `ManifestError` をそのまま上げる（止めて報告）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from src.market.fsds.gate import CandidateStats, GateMismatch, load_baseline
from src.market.fsds.gate_rerun import (
    SCENE_SAME,
    WindowSets,
    build_next_baseline,
    carried_reps,
    compare_coverage,
    compare_rerun,
    load_verified_baseline,
)
from src.market.fsds.key_manifest import diff_overlap, manifest_quarters
from src.market.fsds.window_record import PreviousWindow, WindowRecordError

# 次回用基準の generator.tool（計画 F8）
_GENERATOR_TOOL = "src.market.fsds.gate_rerun"

_ABSENT = "<なし>"


class RerunRefused(Exception):
    """2回目以降の前提を満たさないので実行しない（`refused`。本番に触る前）。"""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class RerunContext:
    """手順1 で確定した、2回目以降の照合の材料。"""

    previous: PreviousWindow
    sets: WindowSets
    prev_baseline: dict[str, object]
    prev_baseline_id: str
    prev_manifest: Path
    prev_manifest_quarters: dict[str, str]
    new_baseline: dict[str, object] | None
    new_baseline_id: str | None
    carried: list[dict[str, object]]


def _entry_text(entry: dict[str, object], name: str) -> str:
    """前回の committed 行の文字列項目。無い・空・文字列でなければ `WindowRecordError`。"""
    value = entry.get(name)
    if not isinstance(value, str) or not value:
        raise WindowRecordError(
            f"前回の committed 行に {name} がありません（2回目以降の材料が無いので止めます）: "
            f"{value!r}"
        )
    return value


def load_rerun_context(
    previous: PreviousWindow,
    sets: WindowSets,
    baseline_path: Path | None,
) -> RerunContext:
    """手順1（`scenario="rerun"`）。前回の材料を読み、`--baseline` の要否を判定する。

    - 前回の次回用基準: 行の `next_baseline_path` を `next_baseline_id` で照合して読む
    - 前回のキー台帳: 行の `manifest_path` が在り、四半期が前回窓と一致すること
    - `--baseline`: new が空なら渡してはいけない／new が在れば要る。
      渡されたら `scope == "counts-only"` かつ `window == sorted(new)`（F4・F6）
    """
    entry = previous.entry
    prev_id = _entry_text(entry, "next_baseline_id")
    prev_baseline = load_verified_baseline(Path(_entry_text(entry, "next_baseline_path")), prev_id)
    prev_manifest = Path(_entry_text(entry, "manifest_path"))
    if not prev_manifest.is_file():
        raise WindowRecordError(f"前回のキー台帳がありません: {prev_manifest}")
    prev_quarters = manifest_quarters(prev_manifest)
    if sorted(prev_quarters) != list(previous.window):
        raise WindowRecordError(
            f"前回のキー台帳の四半期が前回窓と一致しません"
            f"（台帳 {sorted(prev_quarters)} / 窓 {list(previous.window)}）"
        )

    new_sorted = sorted(sets.new)
    new_baseline: dict[str, object] | None = None
    new_id: str | None = None
    if not sets.new:
        if baseline_path is not None:
            raise RerunRefused(
                "今回の窓に新しい四半期が無いので --baseline は渡せません"
                f"（取り違えの防止。渡された基準: {baseline_path}）"
            )
    else:
        if baseline_path is None:
            raise RerunRefused(
                f"新しい四半期 {new_sorted} があるので、その四半期だけの基準"
                "（tools.fsds_baseline build --counts-only）を --baseline に渡してください"
            )
        new_baseline = load_baseline(baseline_path)
        if new_baseline.get("scope") != "counts-only":
            raise RerunRefused(
                f"--baseline は counts-only の基準である必要があります"
                f"（scope={new_baseline.get('scope')!r}・{baseline_path}）"
            )
        if new_baseline.get("window") != new_sorted:
            raise RerunRefused(
                f"--baseline の窓が新しい四半期と一致しません"
                f"（新しい四半期 {new_sorted} / 基準 {new_baseline.get('window')}）"
            )
        raw_id = new_baseline.get("baseline_id")
        new_id = None if raw_id is None else str(raw_id)

    return RerunContext(
        previous=previous,
        sets=sets,
        prev_baseline=prev_baseline,
        prev_baseline_id=prev_id,
        prev_manifest=prev_manifest,
        prev_manifest_quarters=prev_quarters,
        new_baseline=new_baseline,
        new_baseline_id=new_id,
        carried=carried_reps(prev_baseline, prev_manifest, set(sets.overlap)),
    )


def foreign_quarters(stats: CandidateStats, window: list[str]) -> list[str]:
    """候補の統計に現れた、今回の窓に無い四半期（在れば取り込み側のバグ。計画 Task 4）。"""
    allowed = set(window)
    seen = {
        key.rsplit("|", 1)[-1]
        for key in (*stats.accepted, *stats.dropped, *stats.values)
    }
    return sorted(seen - allowed)


def _rep_mismatches(db_reps: list[dict[str, object]]) -> list[GateMismatch]:
    """引き継いだ代表ファクトのうち、候補の DB の値が期待値と一致しないもの（承認できない）。"""
    out: list[GateMismatch] = []
    for row in db_reps:
        if row.get("match") is True:
            continue
        key = "|".join(str(row.get(name)) for name in ("cik", "tag", "end", "qtrs", "accn"))
        value = row.get("fsds_value")
        out.append(
            GateMismatch(
                "representative_facts",
                key,
                str(row.get("expected")),
                _ABSENT if value is None else str(value),
            )
        )
    return out


def coverage_is_exact(ctx: RerunContext, scenes: dict[str, str]) -> bool:
    """被覆率を完全一致で見るか（全 overlap が `same` で new が空。F5）。"""
    return not ctx.sets.new and all(scenes.get(q) == SCENE_SAME for q in ctx.sets.overlap)


def rerun_mismatches(
    ctx: RerunContext,
    *,
    stats: CandidateStats,
    input_sha: dict[str, str],
    manifest: Path,
    coverage: dict[str, object],
    db_reps: list[dict[str, object]],
) -> tuple[list[GateMismatch], dict[str, str]]:
    """手順8（`scenario="rerun"`）の不一致。戻り値の2つ目は四半期 -> 場面。

    ⚠ DB 側の行数（`_count_mismatches`）と被覆率のパーサ／DB 照合は呼び出し側が足す。
    """
    cells, scenes = compare_rerun(
        stats,
        ctx.prev_baseline,
        ctx.new_baseline,
        sets=ctx.sets,
        input_sha=input_sha,
        prev_manifest_quarters=ctx.prev_manifest_quarters,
    )
    keys = diff_overlap(ctx.prev_manifest, manifest, set(ctx.sets.overlap))
    cov = compare_coverage(
        ctx.prev_baseline, coverage, exact=coverage_is_exact(ctx, scenes)
    )
    return [*cells, *keys, *cov, *_rep_mismatches(db_reps)], scenes


def next_baseline_doc(
    ctx: RerunContext,
    *,
    stats: CandidateStats,
    window: list[str],
    inputs: dict[str, dict[str, object]],
    coverage: dict[str, object],
    run_id: str,
    approved_run: str | None,
    now: datetime,
) -> dict[str, object]:
    """次回用基準の本文（F8）。`rules` は前回基準から引き継ぐ。"""
    return build_next_baseline(
        stats=stats,
        window=window,
        inputs=inputs,
        rules=ctx.prev_baseline.get("rules"),
        coverage=coverage,
        reps=ctx.carried,
        generator={
            "tool": _GENERATOR_TOOL,
            "derived_from": ctx.prev_baseline_id,
            "run_id": run_id,
            "approved_run": approved_run,
            "new_quarter_baseline": ctx.new_baseline_id,
        },
        now=now,
    )
