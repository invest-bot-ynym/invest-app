"""2回目以降の取り込みのセル単位の照合と、次回用基準（計画 B-4b の Task 4）。

計画 `docs/plans/2026-09-23-b4b-rerun-gate.md` の F4・F5・F8。
許容幅は設計 `docs/specs/2026-09-19-db-swap-design.md` の「3. 許容幅」の表をそのまま定数にした。

- 窓は **new（今回だけ）／overlap（両方）／out（前回だけ）** に分ける（F4）。
  overlap の四半期は、前回基準の `inputs` と今回の zip の SHA-256 で場面を決める
  （同じ＝`same`＝完全一致／違う＝`revised`＝許容幅）。new は新規四半期の基準と完全一致。
  out のセルは比べない。
- セル単位の不一致は `kind="cell_out_of_range"`（承認できる）。キーは
  `accepted:<tag|form|quarter>` / `dropped:<reason|tag|quarter>` /
  `distribution:<tag|form|quarter>.<項目>` / `coverage.<項目>`。
- ⚠ **`tools/` を import しない**（`baseline_id` の算法は `tools/fsds_baseline.py` から写した。
  一致はテストで固定する）。
- ⚠ 分布の比較は Decimal で行う（float にしない）。基準の値は文字列。
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from src.market.fsds.gate import (
    BASELINE_SCHEMA,
    BaselineError,
    CandidateStats,
    GateMismatch,
    load_baseline,
)

# 許容幅（設計「3. 許容幅」。入力が変わった四半期＝`revised` にだけ当てる）
_RATIO_LO = Decimal("0.90")
_RATIO_HI = Decimal("1.10")
_FLOOR = 20
_STRICT_DROP = frozenset({"value_invalid", "bad_ddate", "unparsable_row"})
_STRICT_SLACK = 5
_COVERAGE_SLACK = Decimal("0.005")
_DIST_MIN_N = 30
_RATE_SLACK = Decimal("0.02")
_P50_SLACK = Decimal("0.05")
_P1090_SLACK = Decimal("0.10")

# 分布のうち文字列で比べる項目と、Decimal の値で比べる項目（完全一致のとき。gate.py と同じ）
_DIST_TEXT_FIELDS: tuple[str, ...] = ("n", "pos", "neg", "zero", "nonzero_rate")
_DIST_QUANTILES: tuple[tuple[str, Decimal], ...] = (
    ("p10", _P1090_SLACK),
    ("p50", _P50_SLACK),
    ("p90", _P1090_SLACK),
)
_COVERAGE_FIELDS: tuple[str, ...] = ("eligible_ciks", "covered", "rate")

_ABSENT = "<なし>"
_CELL_KIND = "cell_out_of_range"

SCENE_SAME = "same"
SCENE_REVISED = "revised"
SCENE_NEW = "new"


@dataclass(frozen=True)
class WindowSets:
    """前回窓と今回窓の集合差（F4）。3つは互いに素。"""

    new: frozenset[str]
    overlap: frozenset[str]
    out: frozenset[str]


def window_sets(prev: Iterable[str], cur: Iterable[str]) -> WindowSets:
    """`new = 今回 − 前回`・`overlap = 今回 ∩ 前回`・`out = 前回 − 今回`（件数を仮定しない）。"""
    p = frozenset(prev)
    c = frozenset(cur)
    return WindowSets(new=c - p, overlap=c & p, out=p - c)


# --- baseline_id ------------------------------------------------------------------


def _dumps(doc: dict[str, object]) -> str:
    """`tools/fsds_baseline.py` の `_dumps` と同じ直列化（id の計算対象）。"""
    return json.dumps(doc, ensure_ascii=False, indent=1, sort_keys=True)


def baseline_id_of(doc: dict[str, object]) -> str:
    """`generated_at` と `baseline_id` を除いた本文の SHA-256 先頭16桁（tools と同じ算法）。"""
    body = {k: v for k, v in doc.items() if k not in ("generated_at", "baseline_id")}
    return hashlib.sha256(_dumps(body).encode("utf-8")).hexdigest()[:16]


def load_verified_baseline(path: Path, expected_id: str) -> dict[str, object]:
    """load_baseline のうえで baseline_id_of(本文) == expected_id を確かめる。違えば BaselineError。

    ⚠ 本文に書かれた `baseline_id` も `expected_id` と一致することを求める
    （記録だけを信じない＝本文から再計算した値と、記録の値の両方を照合する）。
    """
    doc = load_baseline(path)
    computed = baseline_id_of(doc)
    stored = doc.get("baseline_id")
    if computed != expected_id or stored != expected_id:
        raise BaselineError(
            f"基準の id が合わない: {path}（期待 {expected_id}・本文から再計算 {computed}・"
            f"記録 {stored!r}）"
        )
    return doc


# --- 比較の部品 -------------------------------------------------------------------


def _quarter_of(cell: str) -> str:
    """セルのキー（`tag|form|quarter` / `reason|tag|quarter`）の末尾の四半期。"""
    return cell.rsplit("|", 1)[-1]


def _dict_section(
    doc: dict[str, object], name: str, label: str, out: list[GateMismatch]
) -> dict[str, object]:
    """基準の節を dict として取り出す。無い・形が違えば `kind="baseline"` を積んで空を返す。"""
    section = doc.get(name)
    if isinstance(section, dict):
        return section
    out.append(GateMismatch("baseline", f"{label}.{name}", str(section), "<dict が要る>"))
    return {}


def _as_int(value: object) -> int | None:
    """件数として読む。読めなければ None（呼び出し側で不一致にする）。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    try:
        return int(str(value))
    except ValueError:
        return None


def _as_decimal(value: object) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return None


def _accepted_ok(base: int, cand: int) -> bool:
    """採用行数の許容幅（`revised`）。⚠ 非0→0 は床の内側でも不可。"""
    if base == 0:
        return cand <= _FLOOR
    if cand == 0:
        return False
    ratio = Decimal(cand) / Decimal(base)
    return _RATIO_LO <= ratio <= _RATIO_HI or abs(cand - base) <= _FLOOR


def _dropped_ok(reason: str, base: int, cand: int) -> bool:
    """破棄件数の許容幅（`revised`）。上限だけを見る（減るのは許す）。"""
    if reason in _STRICT_DROP:
        return cand <= base + _STRICT_SLACK
    return Decimal(cand) <= max(Decimal(base) * _RATIO_HI, Decimal(base + _FLOOR))


class _CellContext:
    """1つの四半期のセルを比べるときの共通情報（不一致に載せる四半期と SHA）。"""

    def __init__(self, quarter: str, scene: str, sha_old: str, sha_new: str) -> None:
        self.quarter = quarter
        self.scene = scene
        self.sha_old = sha_old
        self.sha_new = sha_new

    def mismatch(self, key: str, baseline: str, candidate: str) -> GateMismatch:
        return GateMismatch(
            _CELL_KIND, key, baseline, candidate,
            quarter=self.quarter, sha_old=self.sha_old, sha_new=self.sha_new,
        )


def _compare_count_cells(
    section: str,
    base: dict[str, object],
    cand: dict[str, int],
    ctx: dict[str, _CellContext],
    out: list[GateMismatch],
) -> None:
    """採用行数・破棄件数のセルを比べる。`ctx` に無い四半期のセルは見ない。

    前回に在って候補に無いセルは候補0、候補に在って前回に無いセルは基準0として比べる。
    """
    keys = {k for k in base.keys() | cand.keys() if _quarter_of(k) in ctx}
    for key in sorted(keys):
        c = ctx[_quarter_of(key)]
        b_text = str(base[key]) if key in base else _ABSENT
        c_text = str(cand[key]) if key in cand else _ABSENT
        b_n = _as_int(base[key]) if key in base else 0
        c_n = cand.get(key, 0)
        if b_n is None:
            out.append(c.mismatch(f"{section}:{key}", b_text, c_text))
            continue
        if c.scene == SCENE_REVISED:
            if section == "accepted":
                ok = _accepted_ok(b_n, c_n)
            else:
                ok = _dropped_ok(key.split("|", 1)[0], b_n, c_n)
        else:
            ok = b_n == c_n
        if not ok:
            out.append(c.mismatch(f"{section}:{key}", b_text, c_text))


def _same_decimal(b: object, c: object) -> bool:
    b_val = _as_decimal(b)
    c_val = _as_decimal(c)
    if b_val is None or c_val is None:
        return str(b) == str(c)
    return b_val == c_val


def _within(base: Decimal, cand: Decimal, slack: Decimal) -> bool:
    """`|候補−基準| ≤ |基準|×幅`（基準が 0 なら候補も 0）。"""
    if base == 0:
        return cand == 0
    return abs(cand - base) <= abs(base) * slack


def _compare_dist_exact(
    key: str, b_cell: dict[str, object], c_cell: dict[str, object],
    c: _CellContext, out: list[GateMismatch],
) -> None:
    for name in _DIST_TEXT_FIELDS:
        b = str(b_cell.get(name, _ABSENT))
        cv = str(c_cell.get(name, _ABSENT))
        if b != cv:
            out.append(c.mismatch(f"distribution:{key}.{name}", b, cv))
    for name, _slack in _DIST_QUANTILES:
        b_val = b_cell.get(name, _ABSENT)
        c_val = c_cell.get(name, _ABSENT)
        if not _same_decimal(b_val, c_val):
            out.append(c.mismatch(f"distribution:{key}.{name}", str(b_val), str(c_val)))


def _compare_dist_revised(
    key: str, b_cell: dict[str, object], c_cell: dict[str, object],
    c: _CellContext, out: list[GateMismatch],
) -> None:
    """`revised` の分布。両側とも `n ≥ 30` のセルだけ見る（`n < 30` はキー単位の審査に任せる）。"""
    b_n = _as_int(b_cell.get("n"))
    c_n = _as_int(c_cell.get("n"))
    if b_n is None or c_n is None or b_n <= 0 or c_n <= 0:
        out.append(
            c.mismatch(f"distribution:{key}.n", str(b_cell.get("n")), str(c_cell.get("n")))
        )
        return
    if b_n < _DIST_MIN_N or c_n < _DIST_MIN_N:
        return

    # nonzero_rate と符号比（pos/n・neg/n・zero/n）は ±2 ポイント
    b_rate = _as_decimal(b_cell.get("nonzero_rate"))
    c_rate = _as_decimal(c_cell.get("nonzero_rate"))
    if b_rate is None or c_rate is None or abs(c_rate - b_rate) > _RATE_SLACK:
        out.append(
            c.mismatch(
                f"distribution:{key}.nonzero_rate",
                str(b_cell.get("nonzero_rate")), str(c_cell.get("nonzero_rate")),
            )
        )
    for name in ("pos", "neg", "zero"):
        b_cnt = _as_int(b_cell.get(name))
        c_cnt = _as_int(c_cell.get(name))
        if (
            b_cnt is None
            or c_cnt is None
            or abs(Decimal(c_cnt) / Decimal(c_n) - Decimal(b_cnt) / Decimal(b_n)) > _RATE_SLACK
        ):
            out.append(
                c.mismatch(
                    f"distribution:{key}.{name}", str(b_cell.get(name)), str(c_cell.get(name))
                )
            )
    # 分位点は p50 ±5%・p10/p90 ±10%
    for name, slack in _DIST_QUANTILES:
        b_q = _as_decimal(b_cell.get(name))
        c_q = _as_decimal(c_cell.get(name))
        if b_q is None or c_q is None or not _within(b_q, c_q, slack):
            out.append(
                c.mismatch(
                    f"distribution:{key}.{name}", str(b_cell.get(name)), str(c_cell.get(name))
                )
            )


def _compare_dist_cells(
    base: dict[str, object],
    cand: dict[str, dict[str, object]],
    ctx: dict[str, _CellContext],
    out: list[GateMismatch],
) -> None:
    """分布のセルを比べる。`ctx` に無い四半期のセルは見ない。

    完全一致の場面ではセルの欠落・余剰も不一致。`revised` の欠落・余剰は
    採用行数の比較が受け持つので、ここでは見ない。
    """
    keys = {k for k in base.keys() | cand.keys() if _quarter_of(k) in ctx}
    for key in sorted(keys):
        c = ctx[_quarter_of(key)]
        b_cell = base.get(key)
        c_cell = cand.get(key)
        if not isinstance(b_cell, dict) or c_cell is None:
            # revised でのセルの出入りは採用行数の比較に任せる（⚠ 形の壊れたセルは落とす）
            if c.scene == SCENE_REVISED and (b_cell is None or c_cell is None):
                continue
            out.append(
                c.mismatch(
                    f"distribution:{key}",
                    _ABSENT if b_cell is None else str(b_cell),
                    _ABSENT if c_cell is None else str(c_cell),
                )
            )
            continue
        if c.scene == SCENE_REVISED:
            _compare_dist_revised(key, b_cell, c_cell, c, out)
        else:
            _compare_dist_exact(key, b_cell, c_cell, c, out)


def _input_sha_of(inputs: dict[str, object], quarter: str) -> str | None:
    entry = inputs.get(quarter)
    if isinstance(entry, dict):
        sha = entry.get("sha256")
        return sha if isinstance(sha, str) else None
    return None


def compare_rerun(
    stats: CandidateStats,
    prev: dict[str, object],
    new_baseline: dict[str, object] | None,
    *,
    sets: WindowSets,
    input_sha: dict[str, str],
    prev_manifest_quarters: dict[str, str],
) -> tuple[list[GateMismatch], dict[str, str]]:
    """F4・F5 のセル単位の検査。戻り値の2つ目は四半期 -> 場面（"same" / "revised" / "new"）。

    - 前回台帳の四半期と SHA（`prev_manifest_quarters`）が前回基準の `inputs` と
      食い違えば `kind="baseline"`（どちらかの記録が壊れている）。
    - overlap: 前回基準の SHA と今回の SHA が同じなら完全一致、違えば許容幅。
      今回の SHA が無い四半期は `kind="input_sha"` を返し、場面を付けずに完全一致で比べる。
    - new: `new_baseline`（`scope == "counts-only"`・`window == sorted(new)`）と完全一致。
      new が在るのに `new_baseline` が無い、new が空なのに渡された、はどちらも
      `kind="baseline"`（key `new_baseline`）。
    - 被覆率・代表ファクト・キー単位の差はここでは見ない（`compare_coverage` /
      `carried_reps` / キー台帳）。
    """
    out: list[GateMismatch] = []
    scenes: dict[str, str] = {}
    ctx: dict[str, _CellContext] = {}

    prev_inputs = _dict_section(prev, "inputs", "prev", out)

    # 前回台帳と前回基準の inputs の照合（四半期の欠落・余剰も）
    for quarter in sorted(prev_inputs.keys() | prev_manifest_quarters.keys()):
        b_sha = _input_sha_of(prev_inputs, quarter)
        m_sha = prev_manifest_quarters.get(quarter)
        if b_sha is None or m_sha is None or b_sha != m_sha:
            out.append(
                GateMismatch(
                    "baseline", f"prev_manifest:{quarter}",
                    _ABSENT if b_sha is None else b_sha,
                    _ABSENT if m_sha is None else m_sha,
                    quarter=quarter,
                )
            )

    # overlap の場面
    for quarter in sorted(sets.overlap):
        old = _input_sha_of(prev_inputs, quarter)
        new = input_sha.get(quarter)
        if old is None:
            out.append(GateMismatch("baseline", f"prev.inputs.{quarter}", _ABSENT, str(new),
                                    quarter=quarter))
            ctx[quarter] = _CellContext(quarter, SCENE_SAME, "", new or "")
            continue
        if new is None:
            out.append(GateMismatch("input_sha", quarter, old, _ABSENT, quarter=quarter))
            ctx[quarter] = _CellContext(quarter, SCENE_SAME, old, "")
            continue
        scene = SCENE_SAME if old == new else SCENE_REVISED
        scenes[quarter] = scene
        ctx[quarter] = _CellContext(quarter, scene, old, new)

    if ctx:
        _compare_count_cells(
            "accepted", _dict_section(prev, "accepted", "prev", out), stats.accepted, ctx, out
        )
        _compare_count_cells(
            "dropped", _dict_section(prev, "dropped", "prev", out), stats.dropped, ctx, out
        )
        _compare_dist_cells(
            _dict_section(prev, "distribution", "prev", out), stats.distribution(), ctx, out
        )

    # new の四半期
    if not sets.new:
        if new_baseline is not None:
            out.append(GateMismatch("baseline", "new_baseline", "<渡してはいけない>", "渡された"))
    elif new_baseline is None:
        out.append(GateMismatch("baseline", "new_baseline", "<要る>", _ABSENT))
    else:
        _compare_new(stats, new_baseline, sets.new, input_sha, scenes, out)

    return out, scenes


def _compare_new(
    stats: CandidateStats,
    nb: dict[str, object],
    new: frozenset[str],
    input_sha: dict[str, str],
    scenes: dict[str, str],
    out: list[GateMismatch],
) -> None:
    """新規四半期を、新規四半期だけの基準（F6）と完全一致で比べる。"""
    if nb.get("schema") != BASELINE_SCHEMA:
        out.append(GateMismatch("baseline", "new_baseline.schema", BASELINE_SCHEMA,
                                str(nb.get("schema"))))
    if nb.get("scope") != "counts-only":
        out.append(GateMismatch("baseline", "new_baseline.scope", "counts-only",
                                str(nb.get("scope"))))
    if nb.get("window") != sorted(new):
        out.append(GateMismatch("baseline", "new_baseline.window", str(sorted(new)),
                                str(nb.get("window"))))

    nb_inputs = _dict_section(nb, "inputs", "new_baseline", out)
    ctx: dict[str, _CellContext] = {}
    for quarter in sorted(new):
        b_sha = _input_sha_of(nb_inputs, quarter)
        c_sha = input_sha.get(quarter)
        if b_sha is None or c_sha is None or b_sha != c_sha:
            out.append(
                GateMismatch(
                    "input_sha", quarter,
                    _ABSENT if b_sha is None else b_sha,
                    _ABSENT if c_sha is None else c_sha,
                    quarter=quarter,
                )
            )
        scenes[quarter] = SCENE_NEW
        ctx[quarter] = _CellContext(quarter, SCENE_NEW, b_sha or "", c_sha or "")

    _compare_count_cells(
        "accepted", _dict_section(nb, "accepted", "new_baseline", out), stats.accepted, ctx, out
    )
    _compare_count_cells(
        "dropped", _dict_section(nb, "dropped", "new_baseline", out), stats.dropped, ctx, out
    )
    _compare_dist_cells(
        _dict_section(nb, "distribution", "new_baseline", out), stats.distribution(), ctx, out
    )


def compare_coverage(
    prev: dict[str, object], cand: dict[str, object], *, exact: bool
) -> list[GateMismatch]:
    """被覆率（F5）。`exact` なら3項目の完全一致、そうでなければ `候補 ≥ 前回 − 0.5pt`。

    ⚠ `exact` は「全四半期が same で new が空」のとき（決めるのは呼び出し側）。
    前回基準に `coverage` が無い・形が違う・率が数で読めない場合は `kind="baseline"`。
    """
    out: list[GateMismatch] = []
    base = prev.get("coverage")
    if not isinstance(base, dict):
        return [GateMismatch("baseline", "prev.coverage", str(base), "<dict が要る>")]
    if exact:
        for name in _COVERAGE_FIELDS:
            b = str(base.get(name, _ABSENT))
            c = str(cand.get(name, _ABSENT))
            if b != c:
                out.append(GateMismatch(_CELL_KIND, f"coverage.{name}", b, c))
        return out
    b_rate = _as_decimal(base.get("rate"))
    if b_rate is None:
        return [GateMismatch("baseline", "prev.coverage.rate", str(base.get("rate")), "<数が要る>")]
    c_rate = _as_decimal(cand.get("rate"))
    if c_rate is None or c_rate < b_rate - _COVERAGE_SLACK:
        out.append(
            GateMismatch(_CELL_KIND, "coverage.rate", str(base.get("rate")), str(cand.get("rate")))
        )
    return out


def carried_reps(
    prev: dict[str, object], prev_manifest: Path, overlap: set[str]
) -> list[dict[str, object]]:
    """前回基準の代表ファクトのうち accn が前回台帳の overlap に在るもの。

    台帳は読み取り専用で開く。順序は前回基準の並びのまま。`accn` が無い行は除く。
    ⚠ 台帳を読めない・代表ファクトの節の形が違う場合は `BaselineError`（黙って空にしない）。
    """
    reps = prev.get("representative_facts")
    if not isinstance(reps, list):
        raise BaselineError(f"前回基準の representative_facts が list でない: {reps!r}")
    if not prev_manifest.is_file():
        raise BaselineError(f"キー台帳が無い: {prev_manifest}")
    quarters = sorted(overlap)
    if not quarters:
        return []
    uri = f"{prev_manifest.resolve().as_uri()}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True)
    except sqlite3.Error as exc:
        raise BaselineError(f"キー台帳を読めない: {prev_manifest}（{exc}）") from exc
    try:
        placeholders = ",".join("?" for _ in quarters)
        sql = f"SELECT 1 FROM facts WHERE accn = ? AND quarter IN ({placeholders}) LIMIT 1"
        kept: list[dict[str, object]] = []
        for row in reps:
            if not isinstance(row, dict):
                raise BaselineError(f"代表ファクトの行が dict でない: {row!r}")
            accn = row.get("accn")
            if not isinstance(accn, str):
                continue
            if conn.execute(sql, (accn, *quarters)).fetchone() is not None:
                kept.append(dict(row))
        return kept
    except sqlite3.Error as exc:
        raise BaselineError(f"キー台帳を読めない: {prev_manifest}（{exc}）") from exc
    finally:
        conn.close()


# --- 次回用基準（F8） -------------------------------------------------------------


def build_next_baseline(
    *,
    stats: CandidateStats,
    window: list[str],
    inputs: dict[str, dict[str, object]],
    rules: object,
    coverage: dict[str, object],
    reps: list[dict[str, object]],
    generator: dict[str, object],
    now: datetime,
) -> dict[str, object]:
    """次回用基準の本文を作り、`baseline_id` を足して返す（書き出しは `write_baseline`）。

    統計は今回のパーサ統計をそのまま写す（各セルがゲートを通過した値であることは
    呼び出し側の前提。F8「統計を候補から写すことの位置づけ」）。
    """
    doc: dict[str, object] = {
        "schema": BASELINE_SCHEMA,
        "generated_at": now.isoformat(timespec="seconds"),
        "generator": dict(generator),
        "window": sorted(window),
        "inputs": {q: dict(v) for q, v in inputs.items()},
        "rules": rules,
        "accepted": dict(stats.accepted),
        "dropped": dict(stats.dropped),
        "coverage": dict(coverage),
        "distribution": stats.distribution(),
        "representative_facts": [dict(r) for r in reps],
    }
    doc["baseline_id"] = baseline_id_of(doc)
    return doc


def write_baseline(cache_dir: Path, doc: dict[str, object]) -> Path:
    """`<cache_dir>/baselines/<baseline_id>.json` へ書く（一時ファイル → `os.replace`）。

    ⚠ 本文から再計算した id が `doc["baseline_id"]` と違えば書かずに `BaselineError`。
    """
    stored = doc.get("baseline_id")
    computed = baseline_id_of(doc)
    if stored != computed:
        raise BaselineError(f"基準の id が本文と合わない（記録 {stored!r}・再計算 {computed}）")
    out_dir = cache_dir / "baselines"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{computed}.json"
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_text(_dumps(doc) + "\n", encoding="utf-8")
    os.replace(tmp, out)
    return out
