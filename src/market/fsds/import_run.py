"""FSDS の取り込み本体と差し替え（計画 B-4a の Task 6・B-4b の Task 5）。

正本: `docs/specs/2026-09-19-db-swap-design.md` 2-1節（手順0〜12・sidecar・
「手順11 が失敗したとき」）と 2-2節「2026-09-23 に確定した値」。
計画: `docs/plans/2026-09-23-b4a-import-and-initial-swap.md`（E1・E2・E5・E7・Task 6）、
`docs/plans/2026-09-23-b4b-rerun-gate.md`（F3〜F5・F7〜F9・Task 5）。

⚠ **手順の番号は設計・計画の番号をそのまま使う**（summary.json の `last_step` も同じ番号）。
⚠ **場面（scenario）は手順1 で窓記録から決める**（B-4b 計画 F3・F4）:
`initial`（前回窓なし＝B-4a の初回）／`initial-after-disjoint`（前回窓と重ならない＝
初回の規則。方式A の確認は掛けない）／`rerun`（重なる＝前回の次回用基準とキー台帳で照合。
固有の処理は `import_rerun.py`）。
⚠ **ロックは呼び出し側（CLI の `run_lock`）が持つ**（E6。ここでは取らない）。
⚠ **例外で抜けるどの経路でも作業用コピーを残し、`summary.json` に最後に通った手順を書く。**
作業用コピーを消すのは手順12 を通った後だけ（E5）。

テストのために、git の取得元（`GitProbe`）と途中へ割り込む口（`ImportHooks`）を
keyword-only 引数で差し替えられる。本番の呼び出しでは既定値のまま使う。
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import traceback
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Protocol

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from src.market.fsds.approvals import resolved
from src.market.fsds.archive import sha256_of
from src.market.fsds.cache import verified_zip
from src.market.fsds.convert import group_filings_by_cik, to_fact_input
from src.market.fsds.gate import (
    CandidateStats,
    GateMismatch,
    collect_stats,
    compare_initial,
    load_baseline,
)
from src.market.fsds.gate_rerun import window_sets, write_baseline
from src.market.fsds.import_rerun import (
    RerunContext,
    RerunRefused,
    foreign_quarters,
    load_rerun_context,
    next_baseline_doc,
    rerun_mismatches,
)
from src.market.fsds.key_manifest import ManifestWriter, manifest_quarters
from src.market.fsds.parse import ParseResult, Submission, parse_zip
from src.market.fsds.quarter import Quarter
from src.market.fsds.window_record import (
    WindowPhase,
    append_phase,
    read_history,
    resolve_previous,
    window_record_path,
)
from src.storage.db_swap import (
    generation_of,
    make_backup,
    make_working_copy,
    prepare_schema,
    promote,
    recover_sidecars,
    restore,
)
from src.storage.facts_repo import add_facts
from src.storage.models import FinancialFact, Security, SubmissionMeta
from src.storage.promotion import verify_promotion_target
from src.storage.submissions_repo import (
    SOURCE_API,
    SOURCE_FSDS,
    delete_stale_fsds_metas,
    put_fsds_submission_metas,
)

# 方式A の DB を動かせるコミット（設計 3-1節。docs/DEVELOPMENT_STATUS.md「A_COMPAT_SHA」）。
# ⚠ `git rev-parse HEAD` ではない（B-4 の時点の HEAD は方式B のコード）。
# ⚠ `tools/acompat_check.py` の `EXPECTED_SHA` と同じ値（src は tools を import しない）
A_COMPAT_SHA = "5cbc1e1867b7a98813065dba07fc9efee450390c"

STATUS_PROMOTED = "promoted"
STATUS_STOPPED = "stopped"
STATUS_RESTORED = "restored"
STATUS_REFUSED = "refused"

# 場面（B-4b 計画 F4・F9。窓記録の `scenario` にも同じ値を書く）
SCENARIO_INITIAL = "initial"
SCENARIO_INITIAL_AFTER_DISJOINT = "initial-after-disjoint"
SCENARIO_RERUN = "rerun"

# キー台帳のファイル名（`<cache_dir>/gate/<run_id>/keys.sqlite`。F2）
_MANIFEST_NAME = "keys.sqlite"

# 作業用コピー・隔離先の置き場（昇格先の親の下。E5）
_WORK_DIRNAME = "fsds_work"
_QUARANTINE_DIRNAME = "quarantine"

_SHA_HEX = frozenset("0123456789abcdef")


class GitError(Exception):
    """git から値を取れない。先へ進まない（fail-closed）。"""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class GitProbe(Protocol):
    """手順0・4・10 が使う git の値の取得元（テストで差し替える）。"""

    def status_porcelain(self) -> str: ...

    def head(self) -> str: ...

    def toplevel(self) -> Path: ...


@dataclass(frozen=True)
class SubprocessGit:
    """本物の git を呼ぶ `GitProbe`。`cwd=None` なら呼び出し時の作業ディレクトリ。

    ⚠ 画面起動前の検証（E7 の `fsds-release-check`）も cwd の worktree を見るので、
    既定の cwd をそろえる。
    """

    cwd: Path | None = None

    def _run(self, *args: str) -> str:
        try:
            completed = subprocess.run(
                ["git", *args],
                cwd=self.cwd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
        except OSError as exc:
            raise GitError(f"git を実行できません: {exc}") from exc
        if completed.returncode != 0:
            detail = completed.stderr.strip() or "（メッセージなし）"
            raise GitError(
                f"git {' '.join(args)} が失敗しました"
                f"（終了コード {completed.returncode}）: {detail}"
            )
        return completed.stdout

    def status_porcelain(self) -> str:
        return self._run("status", "--porcelain")

    def head(self) -> str:
        return self._run("rev-parse", "HEAD").strip()

    def toplevel(self) -> Path:
        # ⚠ 改行だけを落とす（末尾に空白を持つ正当なパスを壊さない。promotion.py と同じ）
        return Path(self._run("rev-parse", "--show-toplevel").rstrip("\r\n"))


@dataclass(frozen=True)
class ImportHooks:
    """テスト用の割り込み口。本番の呼び出しでは既定（何もしない）のまま。

    - `after_step`: 手順を通るたびに、その番号（`"0"`・`"2-3"`・`"5"` など）で呼ぶ。
      例: 手順5 の後で本番へ書き込み、手順10 の世代照合で止まることを確かめる。
    - `post_swap_check`: 手順11 の検査に足す検査。返した不一致は手順11 の失敗として扱う。
    """

    after_step: Callable[[str], None] | None = None
    post_swap_check: Callable[[Path], list[GateMismatch]] | None = None


@dataclass(frozen=True)
class ImportOptions:
    """`baseline` は初回系では今回の窓全体の基準（必須）、`rerun` では新規四半期だけの
    counts-only 基準（新規四半期が無ければ `None` でなければならない）。
    `approved_run` は承認を参照する run_id（`rerun` のときだけ受け付ける。F7）。
    """

    quarters: tuple[Quarter, ...]
    baseline: Path | None
    cache_dir: Path
    stop_before_replace: bool = False
    approved_run: str | None = None


@dataclass(frozen=True)
class ImportOutcome:
    """`status` は `promoted` / `stopped` / `restored` / `refused`。"""

    status: str
    run_id: str
    message: str


class _Stop(Exception):
    """手順の途中で止める（fail-closed）。`status` と報告文を運ぶ。"""

    def __init__(self, status: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def run_id_of(now: datetime) -> str:
    """`YYYYMMDDTHHMMSSZ`（UTC。E5）。naive は UTC とみなす。"""
    aware = now if now.tzinfo is not None else now.replace(tzinfo=UTC)
    return aware.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def run_import(
    opts: ImportOptions,
    *,
    prod: Path,
    now: datetime,
    git: GitProbe | None = None,
    hooks: ImportHooks | None = None,
) -> ImportOutcome:
    """手順0〜12（設計 2-1節）を順に実行する。

    ⚠ 呼び出し側が `run_lock` を保持していること（E6）。
    ⚠ 戻り値の `status` が `promoted` 以外なら、画面を再開しない
    （`restored` でもコードを `A_COMPAT_SHA` へ戻してからでないと再開できない）。
    """
    return _Run(
        opts=opts,
        prod_arg=prod,
        now=now,
        git=git if git is not None else SubprocessGit(),
        hooks=hooks if hooks is not None else ImportHooks(),
    ).execute()


# --- DB 側の照合（E2 の①〜⑤） ------------------------------------------------------


def _json_dumps(doc: object) -> str:
    return json.dumps(doc, ensure_ascii=False, sort_keys=True, default=str)


def _write_atomic(path: Path, text: str) -> None:
    """一時名へ書いてから `os.replace` で置く（途中で切れた記録を残さない）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _integrity_rows(db: Path) -> list[tuple[object, ...]]:
    """`PRAGMA integrity_check` の結果。接続は必ず閉じる。"""
    conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=rw", uri=True)
    try:
        return list(conn.execute("PRAGMA integrity_check").fetchall())
    finally:
        conn.close()


def _rate(covered: int, eligible: int) -> str:
    """被覆率の文字列。基準生成器と同じ式（小数4桁・ROUND_HALF_UP・分母0なら 0.0000）。"""
    if eligible == 0:
        return str(Decimal("0.0000"))
    return str(
        (Decimal(covered) / Decimal(eligible)).quantize(
            Decimal("0.0001"), rounding=ROUND_HALF_UP
        )
    )


def _coverage(eligible: set[int], covered_ciks: set[int]) -> dict[str, object]:
    covered = len(eligible & covered_ciks)
    return {
        "eligible_ciks": len(eligible),
        "covered": covered,
        "rate": _rate(covered, len(eligible)),
    }


@dataclass
class _DbView:
    """DB から読んだ照合材料（E2 の①③④⑤）。"""

    facts_rows: int
    # FSDS 由来の行だけ（照合③の対象。計画 2026-09-23-b5 の G4）
    metas_rows: int
    # submissions API 由来の行（summary に記録するだけで、照合には使わない）
    api_metas_rows: int
    eligible: set[int]
    fact_ciks: set[int]
    reps: list[dict[str, object]]

    @property
    def coverage(self) -> dict[str, object]:
        return _coverage(self.eligible, self.fact_ciks)


def _text_or_none(value: object) -> str | None:
    return None if value is None else str(value)


def _rep_from_db(session: Session, base_row: object) -> dict[str, object]:
    """基準の代表ファクト1行に対応する候補の行を、DB の `financial_facts` から作る。

    ⚠ 引く行のキー `(cik, tag, end, qtrs, accn)` は**基準の行から取る**
    （方式A の行との対応づけは基準生成器が済ませている。候補の DB には方式A の行が無い）。
    `fsds_value` は DB の `val / scale`、`expected` は基準の期待値（FSDS とは別経路で固定した値）、
    `match` は両者が Decimal の値で等しいか。行が無い・読めないときは `fsds_value=None`・
    `match=False` にして、照合で不一致になるようにする（黙って飛ばさない）。
    """
    row = base_row if isinstance(base_row, dict) else {}
    cik = _text_or_none(row.get("cik"))
    tag = _text_or_none(row.get("tag"))
    end = _text_or_none(row.get("end"))
    qtrs = row.get("qtrs")
    accn = _text_or_none(row.get("accn"))
    expected = row.get("expected")
    out: dict[str, object] = {
        "cik": cik,
        "tag": tag,
        "end": end,
        "qtrs": qtrs,
        "accn": accn,
        "expected": expected,
        "fsds_value": None,
        "match": False,
    }
    if cik is None or tag is None or end is None or qtrs is None or accn is None:
        return out
    try:
        end_date = datetime.strptime(end, "%Y%m%d").date()
        found = session.execute(
            select(FinancialFact.val, FinancialFact.scale).where(
                FinancialFact.cik == int(cik),
                FinancialFact.taxonomy == "us-gaap",
                FinancialFact.tag == tag,
                FinancialFact.end == end_date,
                FinancialFact.qtrs == int(str(qtrs)),
                FinancialFact.accn == accn,
            )
        ).all()
    except ValueError:
        return out
    if len(found) != 1:
        return out
    value = Decimal(found[0][0]) / Decimal(found[0][1])
    out["fsds_value"] = str(value)
    try:
        out["match"] = expected is not None and value == Decimal(str(expected))
    except InvalidOperation:
        out["match"] = False
    return out


def _read_db(db: Path, baseline: dict[str, object]) -> _DbView:
    """DB 側の照合材料を読む。⚠ 接続は `engine.dispose()` まで閉じる（手順9・10 の前提）。"""
    engine = create_engine(f"sqlite:///{db.as_posix()}")
    try:
        with Session(engine) as session:
            facts_rows = session.scalar(
                select(func.count()).select_from(FinancialFact)
            ) or 0
            metas_rows = session.scalar(
                select(func.count())
                .select_from(SubmissionMeta)
                .where(SubmissionMeta.metadata_source == SOURCE_FSDS)
            ) or 0
            api_metas_rows = session.scalar(
                select(func.count())
                .select_from(SubmissionMeta)
                .where(SubmissionMeta.metadata_source == SOURCE_API)
            ) or 0
            eligible = {
                int(c)
                for c in session.scalars(
                    select(Security.cik)
                    .where(Security.eligibility == "eligible")
                    .distinct()
                )
                if c is not None
            }
            fact_ciks = {
                int(c) for c in session.scalars(select(FinancialFact.cik).distinct())
            }
            base_reps = baseline.get("representative_facts")
            reps = [
                _rep_from_db(session, r)
                for r in (base_reps if isinstance(base_reps, list) else [])
            ]
    finally:
        engine.dispose()
    return _DbView(
        facts_rows=int(facts_rows),
        metas_rows=int(metas_rows),
        api_metas_rows=int(api_metas_rows),
        eligible=eligible,
        fact_ciks=fact_ciks,
        reps=reps,
    )


def _count_mismatches(
    view: _DbView, *, expected_facts: int, expected_metas: int
) -> list[GateMismatch]:
    """E2 の①（`financial_facts` の行数）と③（`submission_meta` の FSDS 由来の行数）。"""
    out: list[GateMismatch] = []
    if view.facts_rows != expected_facts:
        out.append(
            GateMismatch("db", "financial_facts_rows", str(expected_facts), str(view.facts_rows))
        )
    if view.metas_rows != expected_metas:
        out.append(
            GateMismatch("db", "submission_meta_rows", str(expected_metas), str(view.metas_rows))
        )
    return out


def _baseline_rep_mismatches(baseline: dict[str, object]) -> list[GateMismatch]:
    """基準の代表ファクトが「一致した行」であることを確かめる。

    ⚠ 基準生成器は1件でも不一致なら基準を書かないが、手で書き換えた基準では
    `match` が偽の行（値が None 同士）が候補と「一致」してしまうので、ここで止める。
    """
    reps = baseline.get("representative_facts")
    if not isinstance(reps, list):
        return []  # 形の違いは compare_initial が kind="baseline" で返す
    out: list[GateMismatch] = []
    for row in reps:
        if not isinstance(row, dict) or row.get("match") is not True:
            key = str(row.get("cik")) if isinstance(row, dict) else str(row)
            out.append(
                GateMismatch("representative_facts", f"{key}.baseline_match", str(row), "True が要る")
            )
    return out


def _db_side_mismatches(
    db: Path,
    baseline: dict[str, object],
    *,
    expected_facts: int,
    expected_metas: int,
) -> list[GateMismatch]:
    """DB だけで行う照合（手順11。E2 の①③④⑤）。

    ④⑤は `compare_initial` に、代表ファクトと被覆率の節だけを持つ基準を渡して比べる
    （比較の規則を gate.py の1か所に保つ。他の節は空同士なので一致する）。
    ⚠ ②（`add_facts` の conflicts）は投入の結果なので DB からは確かめられない（手順7 で止めている）。
    """
    view = _read_db(db, baseline)
    reduced: dict[str, object] = {
        "inputs": {},
        "accepted": {},
        "dropped": {},
        "distribution": {},
        "coverage": baseline.get("coverage"),
        "representative_facts": baseline.get("representative_facts"),
    }
    return [
        *_count_mismatches(view, expected_facts=expected_facts, expected_metas=expected_metas),
        *compare_initial(
            CandidateStats(), reduced, input_sha={}, coverage=view.coverage, reps=view.reps
        ),
        *_baseline_rep_mismatches(baseline),
    ]


def _input_sha_mismatches(
    baseline: dict[str, object], input_sha: dict[str, str]
) -> list[GateMismatch]:
    """解析の前に、zip の SHA-256 を基準の `inputs` と照合する（2-2節 確定値 1「入力の同一性」）。

    ⚠ 1本でも違えば、その基準を当てずに止める（解析に入らない）。手順8 でも
    `compare_initial` がもう一度照合する。
    """
    inputs = baseline.get("inputs")
    base = inputs if isinstance(inputs, dict) else {}
    out: list[GateMismatch] = []
    for quarter in sorted(base.keys() | input_sha.keys()):
        entry = base.get(quarter)
        b = str(entry.get("sha256")) if isinstance(entry, dict) else "<なし>"
        c = input_sha.get(quarter, "<なし>")
        if b != c:
            out.append(GateMismatch("input_sha", quarter, b, c))
    return out


# --- 本体 ------------------------------------------------------------------------


@dataclass
class _Run:
    """1回の実行の状態。`summary.json` へ書く値もここに集める。"""

    opts: ImportOptions
    prod_arg: Path
    now: datetime
    git: GitProbe
    hooks: ImportHooks
    run_id: str = ""
    last_step: str | None = None
    current_step: str | None = None
    summary: dict[str, object] = field(default_factory=dict)
    mismatches: list[GateMismatch] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.run_id = run_id_of(self.now)
        self.gate_dir = self.opts.cache_dir / "gate" / self.run_id
        self.prod: Path | None = None
        self.work: Path | None = None
        self.backup: Path | None = None
        self.backup_info: dict[str, object] | None = None
        self.generation: dict[str, object] | None = None
        self.b_run_sha: str | None = None
        self.release_worktree: str | None = None
        self.baseline_id: str | None = None
        self.window: list[str] = sorted(str(q) for q in self.opts.quarters)
        # 手順1 で決まる（B-4b 計画 F3・F4）
        self.scenario: str | None = None
        self.rerun: RerunContext | None = None
        # 手順7・8 で決まる（窓記録の F9 の項目）
        self.manifest: Path = (self.gate_dir / _MANIFEST_NAME).resolve()
        self.next_baseline_id: str | None = None
        self.next_baseline_path: str | None = None
        self.input_sizes: dict[str, int] = {}
        # 手順8 の DB 側の被覆率（rerun の手順11 で照合する）
        self.gate_coverage: dict[str, object] | None = None

    # --- 骨組み -------------------------------------------------------------------

    def execute(self) -> ImportOutcome:
        try:
            # ⚠ 同じ run_id の記録を上書きしない（別の実行の summary を消さない）
            self.gate_dir.mkdir(parents=True, exist_ok=False)
        except FileExistsError:
            return ImportOutcome(
                STATUS_STOPPED,
                self.run_id,
                f"同じ run_id の記録が既にあります（上書きしません）: {self.gate_dir}",
            )
        try:
            outcome = self._steps()
        except _Stop as stop:
            outcome = self._outcome(stop.status, stop.message)
        except Exception as exc:  # どの例外でも記録を残して止める
            outcome = self._outcome(
                STATUS_STOPPED,
                f"手順{self.current_step} で例外が出たので止めました"
                f"（{type(exc).__name__}: {exc}）",
            )
            self.summary["error"] = {
                "type": type(exc).__name__,
                "message": str(exc),
                "traceback": traceback.format_exc(),
            }
        self._write_summary(outcome)
        return outcome

    def _enter(self, step: str) -> None:
        self.current_step = step

    def _done(self, step: str) -> None:
        self.last_step = step
        self.current_step = None
        if self.hooks.after_step is not None:
            self.hooks.after_step(step)

    def _outcome(self, status: str, message: str) -> ImportOutcome:
        return ImportOutcome(status, self.run_id, message)

    def _write_summary(self, outcome: ImportOutcome) -> None:
        by_kind: dict[str, int] = {}
        for m in self.mismatches:
            by_kind[m.kind] = by_kind.get(m.kind, 0) + 1
        doc: dict[str, object] = {
            **self.summary,
            "run_id": self.run_id,
            "status": outcome.status,
            "message": outcome.message,
            "last_step": self.last_step,
            "failed_step": self.current_step,
            "window": self.window,
            "baseline": None if self.opts.baseline is None else str(self.opts.baseline),
            "baseline_id": self.baseline_id,
            "scenario": self.scenario,
            "approved_run": self.opts.approved_run,
            "manifest_path": str(self.manifest),
            "next_baseline_id": self.next_baseline_id,
            "next_baseline_path": self.next_baseline_path,
            "b_run_sha": self.b_run_sha,
            "release_worktree": self.release_worktree,
            "a_compat_sha": A_COMPAT_SHA,
            "prod": None if self.prod is None else str(self.prod),
            "work": None if self.work is None else str(self.work),
            "backup": self.backup_info,
            "mismatch_count": len(self.mismatches),
            "mismatches_by_kind": by_kind,
        }
        _write_atomic(self.gate_dir / "summary.json", _json_dumps(doc) + "\n")

    def _write_mismatches(self) -> None:
        lines = "".join(_json_dumps(asdict(m)) + "\n" for m in self.mismatches)
        _write_atomic(self.gate_dir / "mismatches.jsonl", lines)

    def _require_clean(self, where: str) -> None:
        porcelain = self.git.status_porcelain()
        if porcelain.strip():
            raise _Stop(
                STATUS_STOPPED,
                f"{where}: 作業ツリーが clean ではありません（git status --porcelain が空でない）",
            )

    def _window_entry(self, phase: WindowPhase) -> dict[str, object]:
        """窓記録の1行（2-2節 確定値 6。E7 で `release_worktree`、B-4b の F9 で
        `manifest_path` / `next_baseline_id` / `next_baseline_path` / `approved_run` /
        `scenario` を足す。パスは絶対パスの文字列）。"""
        entry: dict[str, object] = {
            "phase": phase.value,
            "window": self.window,
            "fixed_at": self.now.isoformat(),
            "b_run_sha": self.b_run_sha,
            "generation": self.generation,
            "baseline_id": self.baseline_id,
            "run_id": self.run_id,
            "release_worktree": self.release_worktree,
            "manifest_path": str(self.manifest),
            "next_baseline_id": self.next_baseline_id,
            "next_baseline_path": self.next_baseline_path,
            "approved_run": self.opts.approved_run,
            "scenario": self.scenario,
        }
        if phase is WindowPhase.ROLLED_BACK:
            entry["a_compat_sha"] = A_COMPAT_SHA
        return entry

    # --- 手順 ---------------------------------------------------------------------

    def _steps(self) -> ImportOutcome:
        self._step0()
        baseline, record = self._step1()
        prod = self._prod()
        self._step2_3(prod)
        self._step4(prod)
        work = self._step5(prod)
        self._step6(work)
        stats, input_sha, expected_facts, expected_metas = self._step7(work, baseline)
        self._step8(work, baseline, stats, input_sha, expected_facts, expected_metas)
        self._step9(work)
        self._step10(prod, work, record)
        restored = self._step11(
            prod, record, self._post_swap_baseline(baseline), expected_facts, expected_metas
        )
        if restored is not None:
            return restored
        return self._step12(record)

    def _prod(self) -> Path:
        assert self.prod is not None  # 手順1 で確定する
        return self.prod

    def _step0(self) -> None:
        """0: `git status --porcelain` が空・`B_RUN_SHA`・`RELEASE_WORKTREE`（E7）。"""
        self._enter("0")
        self._require_clean("手順0")
        head = self.git.head()
        if len(head) != 40 or not set(head) <= _SHA_HEX:
            raise GitError(f"HEAD が40桁の SHA ではありません: {head!r}")
        self.b_run_sha = head
        self.release_worktree = os.path.normcase(str(self.git.toplevel().resolve()))
        self._done("0")

    def _post_swap_baseline(self, baseline: dict[str, object]) -> dict[str, object]:
        """手順11 の DB 側照合に使う基準。

        初回系は `--baseline` そのもの。`rerun` は、被覆率を手順8 の DB 側の値、
        代表ファクトを前回から引き継いだもの（`carried_reps`）に縮めた基準
        （`_db_side_mismatches` が見るのはこの2節だけ）。
        """
        if self.rerun is None:
            return baseline
        return {
            "coverage": self.gate_coverage,
            "representative_facts": self.rerun.carried,
        }

    def _step1(self) -> tuple[dict[str, object], Path]:
        """1: 昇格先の照合・前回窓の解決（F3）→ 場面の決定（F4）・基準の要否と一致。

        - 前回窓なし → `initial`（方式A を確かめる・`--baseline` 必須・窓の一致）
        - 前回窓と重ならない → `initial-after-disjoint`（初回の規則。方式A の確認は掛けない）
        - 重なる → `rerun`（前回の次回用基準とキー台帳を読み、`--baseline` の要否を判定）
        戻り値の基準は、初回系では `--baseline`、`rerun` では新規四半期の基準（無ければ空）。
        ⚠ 窓記録の最後が pending なら `WindowRecordError`（止めて報告）。
        ⚠ ロックは呼び出し側が取っている（E6）。
        """
        self._enter("1")
        self.prod = verify_promotion_target(self.prod_arg)
        record = window_record_path(self.prod)
        previous = resolve_previous(read_history(record))

        quarters = [str(q) for q in self.opts.quarters]
        if len(set(quarters)) != len(quarters):
            raise _Stop(STATUS_STOPPED, f"四半期が重複しています: {quarters}")

        if previous is None:
            self.scenario = SCENARIO_INITIAL
        else:
            sets = window_sets(previous.window, self.window)
            self.summary["previous_run_id"] = previous.entry.get("run_id")
            self.summary["window_sets"] = {
                "new": sorted(sets.new),
                "overlap": sorted(sets.overlap),
                "out": sorted(sets.out),
            }
            if sets.overlap:
                self.scenario = SCENARIO_RERUN
                try:
                    self.rerun = load_rerun_context(previous, sets, self.opts.baseline)
                except RerunRefused as exc:
                    raise _Stop(STATUS_REFUSED, exc.message) from exc
                self.summary["prev_baseline_id"] = self.rerun.prev_baseline_id
                self.baseline_id = self.rerun.new_baseline_id
                self._done("1")
                return (self.rerun.new_baseline or {}), record
            self.scenario = SCENARIO_INITIAL_AFTER_DISJOINT

        # 初回系（initial / initial-after-disjoint）
        if self.opts.approved_run is not None:
            raise _Stop(
                STATUS_REFUSED,
                f"--approved-run は2回目以降（rerun）でだけ使えます（場面: {self.scenario}）",
            )
        if self.opts.baseline is None:
            raise _Stop(
                STATUS_REFUSED,
                f"--baseline に今回の窓全体の基準が要ります（場面: {self.scenario}）",
            )
        if self.scenario == SCENARIO_INITIAL:
            # ⚠ 前回窓と重ならない場合は掛けない（本番は既に方式B なので必ず落ちる。F4）
            self._confirm_method_a(self.prod)

        baseline = load_baseline(self.opts.baseline)
        self.baseline_id = _text_or_none(baseline.get("baseline_id"))
        if baseline.get("window") != self.window:
            raise _Stop(
                STATUS_STOPPED,
                f"指定した四半期が基準の窓と一致しません"
                f"（指定 {self.window} / 基準 {baseline.get('window')}）",
            )
        # 初回系の次回用基準は `--baseline` そのもの（F2・F8）
        self.next_baseline_id = self.baseline_id
        self.next_baseline_path = str(self.opts.baseline.resolve())
        self._done("1")
        return baseline, record

    @staticmethod
    def _confirm_method_a(prod: Path) -> None:
        """窓記録が無いときに初回として扱ってよいか（2-2節「次回の読み方」の表の最終行）。

        `financial_facts` に `qtrs` 列が無い（方式A のスキーマ）、または列はあるが行が0件なら初回。
        ⚠ 確かめられなければ止める（記録が無いことだけで初回にしない＝fail-closed）。
        """
        if not prod.is_file():
            raise _Stop(STATUS_STOPPED, f"本番 DB がありません: {prod}")
        # ⚠ mode=rw（無ければ作らない）。読むと hot journal の巻き戻しが起こりうるが、
        # それは手順2〜3 と同じ整合化で論理データは変えない
        conn = sqlite3.connect(f"{prod.resolve().as_uri()}?mode=rw", uri=True)
        try:
            cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(financial_facts)")}
            rows = (
                int(conn.execute("SELECT count(*) FROM financial_facts").fetchone()[0])
                if "qtrs" in cols
                else 0
            )
        finally:
            conn.close()
        if not cols:
            raise _Stop(
                STATUS_STOPPED, f"本番 DB に financial_facts がありません（方式A と確かめられない）: {prod}"
            )
        if "qtrs" in cols and rows > 0:
            raise _Stop(
                STATUS_STOPPED,
                "窓記録が無いのに、本番 DB が方式B の行を持っています"
                f"（financial_facts {rows} 行）。初回として扱えないので止めます",
            )

    def _step2_3(self, prod: Path) -> None:
        """2〜3: 元の DB の sidecar を回収する（満たさなければ `SwapError` で止まる）。"""
        self._enter("2-3")
        recover_sidecars(prod)
        self._done("2-3")

    def _step4(self, prod: Path) -> None:
        """4: バックアップを取り、`A_COMPAT_SHA` と組にして run の記録へ書く。

        ⚠ 記録の直前と直後で clean を確かめる（3-1節）。
        """
        self._enter("4")
        self.backup = prod.with_name(f"{prod.stem}_{self.run_id}.bak.db")
        self.backup_info = make_backup(prod, self.backup)
        self._require_clean("手順4（記録の直前）")
        _write_atomic(
            self.gate_dir / "backup.json",
            _json_dumps(
                {
                    "run_id": self.run_id,
                    "prod": str(prod),
                    "backup": self.backup_info,
                    "a_compat_sha": A_COMPAT_SHA,
                    "recorded_at": self.now.isoformat(),
                }
            )
            + "\n",
        )
        self._require_clean("手順4（記録の直後）")
        self._done("4")

    def _step5(self, prod: Path) -> Path:
        """5: 作業用コピーを作り、直後に本番の世代を控える（2-1節 b）。"""
        self._enter("5")
        work = prod.parent / _WORK_DIRNAME / self.run_id / prod.name
        make_working_copy(prod, work)
        self.work = work
        self.generation = generation_of(prod)
        self._done("5")
        return work

    def _step6(self, work: Path) -> None:
        """6: 作業用コピーを方式B のスキーマへ上げる（`financial_facts` を空にしてから）。

        ⚠ `financial_facts` を空にするのはマイグレーション（方式A → B）なので、
        本番が既に方式B の場面（`rerun` / `initial-after-disjoint`）では空にならない。
        前回の行（窓外の四半期を含む）が残ると投入が既存行と混ざるので、ここで空にする。
        ⚠ `submission_meta` を空にするのは初回だけ（方式A の API 由来の旧行を消す）。
        2回目以降は API 由来の行を残し、FSDS 由来の行を手順7 で入れ替える（計画 2026-09-23-b5 の G4）。
        """
        self._enter("6")
        prepare_schema(work, clear_submission_meta=self.scenario == SCENARIO_INITIAL)
        if self.scenario != SCENARIO_INITIAL:
            conn = sqlite3.connect(work)
            try:
                conn.execute("DELETE FROM financial_facts")
                conn.commit()
            finally:
                conn.close()
        self._done("6")

    def _step7(
        self, work: Path, baseline: dict[str, object]
    ) -> tuple[CandidateStats, dict[str, str], int, int]:
        """7: 全四半期の zip を確かめ、全部を解析してから作業用コピーへ投入する。

        ⚠ 解析の前に全四半期で `verified_zip` を通す（1本でも落ちたら解析に入らない）。
        ⚠ 投入は全部そろってから: `put_fsds_submission_metas`（CIK ごと）→
        `delete_stale_fsds_metas`（今回の FSDS に無い FSDS 由来の行を消す）→ `add_facts`
        （四半期ごと。conflicts が1件でもあれば止める）。
        戻り値は（候補の統計, 入力の SHA, 期待する facts 行数, 期待する submission_meta 行数）。
        """
        self._enter("7")
        located = [(q, *verified_zip(self.opts.cache_dir, q)) for q in self.opts.quarters]
        input_sha = {str(q): record.sha256 for q, _path, record in located}
        self.input_sizes = {str(q): record.size_bytes for q, _path, record in located}
        self.summary["input_sha"] = input_sha
        if self.rerun is None:
            pre = _input_sha_mismatches(baseline, input_sha)
        elif self.rerun.new_baseline is not None:
            # rerun では new の四半期だけを新規四半期の基準と照合する
            # （overlap の SHA は場面の判定に使うので、ここでは照合しない。F4）
            new = self.rerun.sets.new
            pre = _input_sha_mismatches(
                self.rerun.new_baseline, {q: s for q, s in input_sha.items() if q in new}
            )
        else:
            pre = []
        if pre:
            self.mismatches = pre
            self._write_mismatches()
            raise _Stop(
                STATUS_STOPPED,
                f"zip の SHA-256 が基準の inputs と {len(pre)} 件一致しません（基準を当てずに止めます）",
            )

        stats = CandidateStats()
        parsed: list[tuple[str, dict[str, Submission], ParseResult]] = []
        quarters_doc: dict[str, object] = {}
        self.summary["quarters"] = quarters_doc
        # キー台帳（F2。全場面で書く）。⚠ 四半期ごとに解析の直後に書く
        writer = ManifestWriter(self.manifest)
        try:
            for quarter, path, record in located:
                subs, result = parse_zip(path)
                collect_stats(str(quarter), subs, result, stats)
                writer.add_quarter(str(quarter), record.sha256, subs, list(result.facts))
                parsed.append((str(quarter), subs, result))
                quarters_doc[str(quarter)] = {
                    "sha256": record.sha256,
                    "parsed": True,
                    "submissions": len(subs),
                    "facts": len(result.facts),
                    "dropped": sum(result.dropped.values()),
                }
        finally:
            writer.close()
        written = manifest_quarters(self.manifest)
        if written != input_sha:
            raise _Stop(
                STATUS_STOPPED,
                f"キー台帳の四半期と SHA-256 が今回の入力と一致しません"
                f"（台帳 {sorted(written)} / 窓 {self.window}）",
            )
        foreign = foreign_quarters(stats, self.window)
        if foreign:
            # ⚠ 候補に窓外の四半期が混ざるのは取り込み側のバグ（計画 Task 4）
            raise _Stop(
                STATUS_STOPPED,
                f"候補の統計に今回の窓に無い四半期が混ざっています: {foreign}",
            )

        by_cik, without_accepted = group_filings_by_cik(
            sub for _q, subs, _r in parsed for sub in subs.values()
        )
        expected_metas = len(
            {(cik, filing.accn) for cik, filings in by_cik.items() for filing in filings}
        )
        expected_facts = sum(len(result.facts) for _q, _s, result in parsed)
        insert_doc: dict[str, object] = {
            "submissions_without_accepted": without_accepted,
            "expected_submission_meta_rows": expected_metas,
            "expected_financial_facts_rows": expected_facts,
        }
        self.summary["insert"] = insert_doc

        engine = create_engine(f"sqlite:///{work.as_posix()}")
        try:
            with Session(engine) as session:
                # FSDS が正なので、既存行（API 由来を含む）は FSDS の値で上書きする（契約①）
                metas_inserted = 0
                metas_overwritten = 0
                for cik in sorted(by_cik):
                    put = put_fsds_submission_metas(session, cik, by_cik[cik], now=self.now)
                    metas_inserted += put.inserted
                    metas_overwritten += put.overwritten
                insert_doc["submission_meta_inserted"] = metas_inserted
                insert_doc["submission_meta_overwritten"] = metas_overwritten
                # 窓から外れた四半期の提出（FSDS 由来）だけを消す。API 由来の行は残る
                insert_doc["submission_meta_stale_deleted"] = delete_stale_fsds_metas(
                    session,
                    keep={(cik, f.accn) for cik, fs in by_cik.items() for f in fs},
                )
                facts_new = 0
                facts_skipped = 0
                for label, _subs, result in parsed:
                    added = add_facts(
                        session,
                        tuple(to_fact_input(fact) for fact in result.facts),
                        now=self.now,
                    )
                    facts_new += added.new_count
                    facts_skipped += added.skipped_count
                    if added.conflicts:
                        insert_doc["conflicts"] = len(added.conflicts)
                        self.mismatches = [
                            GateMismatch(
                                "add_facts_conflict",
                                f"{c.cik}|{c.tag}|{c.end.isoformat()}|{c.qtrs}|{c.accn}",
                                f"{c.stored_val}/{c.stored_scale}",
                                f"{c.incoming_val}/{c.incoming_scale}",
                            )
                            for c in added.conflicts
                        ]
                        self._write_mismatches()
                        raise _Stop(
                            STATUS_STOPPED,
                            f"{label} の投入で add_facts の conflicts が "
                            f"{len(added.conflicts)} 件出ました（差し替えません）",
                        )
                insert_doc["financial_facts_new"] = facts_new
                insert_doc["financial_facts_skipped"] = facts_skipped
                insert_doc["conflicts"] = 0
        finally:
            engine.dispose()
        self._done("7")
        return stats, input_sha, expected_facts, expected_metas

    def _step8(
        self,
        work: Path,
        baseline: dict[str, object],
        stats: CandidateStats,
        input_sha: dict[str, str],
        expected_facts: int,
        expected_metas: int,
    ) -> None:
        """8: 受入条件（初回＝基準 JSON と完全一致）と DB 側の①〜⑤（E2）。

        - パーサ出力の統計を `compare_initial` で照合する（被覆率・代表ファクトは DB から作った値）
        - DB 側: ①行数 ②conflicts（手順7 で0件を確認済み）③`submission_meta` の行数
          ④代表ファクト ⑤被覆率。⑤はパーサ出力から数えた値とも一致することを確かめる
        ⚠ `stop_before_replace` ならここで止める（E8 の分類のため。作業用コピーは残す）。
        """
        self._enter("8")
        rerun = self.rerun
        # rerun の代表ファクトは前回から引き継いだものだけを候補の DB から引く（F5）
        view = _read_db(
            work, baseline if rerun is None else {"representative_facts": rerun.carried}
        )
        parser_coverage = _coverage(view.eligible, stats.covered_ciks)
        self.gate_coverage = view.coverage
        if rerun is None:
            mismatches = [
                *compare_initial(
                    stats,
                    baseline,
                    input_sha=input_sha,
                    coverage=view.coverage,
                    reps=view.reps,
                ),
                *_count_mismatches(
                    view, expected_facts=expected_facts, expected_metas=expected_metas
                ),
                *_baseline_rep_mismatches(baseline),
            ]
        else:
            gate, scenes = rerun_mismatches(
                rerun,
                stats=stats,
                input_sha=input_sha,
                manifest=self.manifest,
                coverage=view.coverage,
                db_reps=view.reps,
            )
            mismatches = [
                *gate,
                *_count_mismatches(
                    view, expected_facts=expected_facts, expected_metas=expected_metas
                ),
            ]
            self.summary["scenarios"] = dict(sorted(scenes.items()))
        if parser_coverage != view.coverage:
            mismatches.append(
                GateMismatch(
                    "db", "coverage_parser_vs_db", _json_dumps(parser_coverage), _json_dumps(view.coverage)
                )
            )
        # ⚠ mismatches.jsonl には解決済みも含めて全件を書く（承認はこの run を参照して
        # まとめて行えるようにする）。差し替えの可否は未解決の件数で決める
        self.mismatches = mismatches
        self._write_mismatches()
        unresolved = mismatches
        resolved_count = 0
        if self.opts.approved_run is not None:
            unresolved, resolved_count = resolved(
                self.opts.cache_dir, self.opts.approved_run, mismatches
            )
        self.summary["resolved_count"] = resolved_count
        self.summary["unresolved_count"] = len(unresolved)
        self.summary["conditions"] = {
            "coverage": view.coverage,
            "representative_facts": view.reps,
            "financial_facts_rows": view.facts_rows,
            "submission_meta_rows": view.metas_rows,
            # API 由来の行数は記録だけ（照合しない。計画 2026-09-23-b5 の G4）
            "submission_meta_api_rows": view.api_metas_rows,
            "passed": not unresolved,
        }
        if unresolved:
            raise _Stop(
                STATUS_STOPPED,
                f"受入条件に {len(unresolved)} 件の未解決の不一致があります（差し替えません。"
                f"作業用コピーは残しています: {work}）",
            )
        if rerun is not None:
            # 次回用基準（F8）。ゲートを通ったセルだけから成る
            doc = next_baseline_doc(
                rerun,
                stats=stats,
                window=self.window,
                inputs={
                    q: {"sha256": sha, "size_bytes": self.input_sizes[q]}
                    for q, sha in input_sha.items()
                },
                coverage=view.coverage,
                run_id=self.run_id,
                approved_run=self.opts.approved_run,
                now=self.now,
            )
            path = write_baseline(self.opts.cache_dir, doc)
            self.next_baseline_id = str(doc["baseline_id"])
            self.next_baseline_path = str(path.resolve())
        self._done("8")
        if self.opts.stop_before_replace:
            raise _Stop(
                STATUS_STOPPED,
                f"差し替え前の停止点（--stop-before-replace）で止めました。受入条件は通っています。"
                f"作業用コピー: {work}",
            )

    def _step9(self, work: Path) -> None:
        """9: 作業用コピー側の sidecar を回収する。"""
        self._enter("9")
        recover_sidecars(work)
        self._done("9")

    def _step10(self, prod: Path, work: Path, record: Path) -> None:
        """10: 世代・`HEAD`・clean を照合 → 窓記録 `pending` を耐久化 → `os.replace`。"""
        self._enter("10")
        current = generation_of(prod)
        if current != self.generation:
            self.summary["generation_at_step10"] = current
            raise _Stop(
                STATUS_STOPPED,
                "本番 DB の世代が手順5 から変わりました（外部から更新された可能性）。差し替えません",
            )
        head = self.git.head()
        if head != self.b_run_sha:
            raise _Stop(
                STATUS_STOPPED,
                f"HEAD が B_RUN_SHA と一致しません（{head} / {self.b_run_sha}）。差し替えません",
            )
        self._require_clean("手順10")
        append_phase(record, self._window_entry(WindowPhase.PENDING))
        promote(work, prod)
        self._done("10")

    def _step11(
        self,
        prod: Path,
        record: Path,
        baseline: dict[str, object],
        expected_facts: int,
        expected_metas: int,
    ) -> ImportOutcome | None:
        """11: 差し替えた DB を開き直し、`integrity_check` と DB 側①〜⑤（E2）。

        通れば `None`。落ちたら「手順11 が失敗したとき」で方式A のバックアップへ戻す。
        ⚠ 検査中の例外も失敗として扱う（疑わしい DB を本番に残したまま抜けない）。
        """
        self._enter("11")
        try:
            rows = _integrity_rows(prod)
            problems: list[GateMismatch] = []
            if rows != [("ok",)]:
                problems.append(
                    GateMismatch("post_swap", "integrity_check", "[('ok',)]", str(rows[:5]))
                )
            else:
                problems.extend(
                    _db_side_mismatches(
                        prod,
                        baseline,
                        expected_facts=expected_facts,
                        expected_metas=expected_metas,
                    )
                )
            if self.hooks.post_swap_check is not None:
                problems.extend(self.hooks.post_swap_check(prod))
        except Exception as exc:  # 検査の失敗として復元へ進む
            problems = [
                GateMismatch("post_swap", "exception", "", f"{type(exc).__name__}: {exc}")
            ]
        if not problems:
            self._done("11")
            return None
        self.mismatches = [*self.mismatches, *problems]
        self._write_mismatches()
        return self._restore(prod, record, problems)

    def _restore(
        self, prod: Path, record: Path, problems: list[GateMismatch]
    ) -> ImportOutcome:
        """「手順11 が失敗したとき」1〜5・7。⚠ 画面は再開しない（手順12 へ進まない）。

        3〜4 は `db_swap.restore`（隔離 → 原子的配置）。配置できたら窓記録を `rolled-back` へ。
        5 は復元した DB だけに `integrity_check` と手順4 のハッシュ照合（⚠ 受入条件は当てない）。
        """
        assert self.backup is not None and self.backup_info is not None
        quarantine = prod.parent / _WORK_DIRNAME / self.run_id / _QUARANTINE_DIRNAME
        self.summary["post_swap_problems"] = len(problems)
        self.summary["quarantine"] = str(quarantine)
        try:
            restore(self.backup, prod, quarantine)
        except Exception as exc:  # 手動の復旧が要る状態として報告する
            raise _Stop(
                STATUS_STOPPED,
                f"手順11 の検査が落ち、復元もできませんでした（{type(exc).__name__}: {exc}）。"
                "本番は差し替え後の疑わしい DB のままかもしれません・窓記録は pending のままです。"
                f"画面を停止したまま手動で復旧してください。バックアップ: {self.backup}",
            ) from exc
        append_phase(record, self._window_entry(WindowPhase.ROLLED_BACK))
        rows = _integrity_rows(prod)
        restored_sha = sha256_of(prod)
        if rows != [("ok",)] or restored_sha != self.backup_info.get("sha256"):
            raise _Stop(
                STATUS_STOPPED,
                "手順11 の検査が落ちてバックアップを戻しましたが、戻した DB の検査が合いません"
                f"（integrity_check {rows[:5]}・sha256 {restored_sha} / 期待 "
                f"{self.backup_info.get('sha256')}）。画面を停止したまま手動で復旧してください。"
                f"バックアップ: {self.backup}",
            )
        return self._outcome(
            STATUS_RESTORED,
            f"手順11 の検査が {len(problems)} 件落ちたので、方式A のバックアップへ戻しました。"
            f"画面は再開しません。コードを A_COMPAT_SHA（{A_COMPAT_SHA}）へ戻し、"
            f"起動前の4点検証を通してから再開してください。取り込みは失敗です。"
            f"バックアップ: {self.backup}・隔離した DB: {quarantine}",
        )

    def _step12(self, record: Path) -> ImportOutcome:
        """12: 窓記録 `committed` → `promoted`。作業用コピーのディレクトリを片付ける（E5）。

        ⚠ 画面の再開は運用（起動前に `fsds-release-check` の4点検証を通す。E7）。
        """
        self._enter("12")
        append_phase(record, self._window_entry(WindowPhase.COMMITTED))
        message = (
            f"差し替えました（run_id={self.run_id}・B_RUN_SHA={self.b_run_sha}）。"
            f"バックアップ: {self.backup}"
        )
        assert self.work is not None
        try:
            # ⚠ 空のときだけ消える rmdir を使う（本体は差し替えで移動済み。
            # 予期しないファイルが残っていれば消さずに残す）
            self.work.parent.rmdir()
        except OSError as exc:
            message += f"。⚠ 作業用コピーのディレクトリを片付けられませんでした（{exc}）"
        self._done("12")
        return self._outcome(STATUS_PROMOTED, message)
