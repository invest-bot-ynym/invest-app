"""候補（実パーサの出力）の統計と、基準 JSON との照合（計画 B-4a の Task 3）。

計画 `docs/plans/2026-09-23-b4a-import-and-initial-swap.md` の E2〜E4。
設計 `docs/specs/2026-09-19-db-swap-design.md` 2-2節（初回＝基準 JSON と完全一致）。

- `CandidateStats` は基準 JSON（`tools/fsds_baseline.py` の出力）と**同じ形**で数える
  （採用 `tag|form|quarter`・破棄 `reason|tag|quarter`・分布 `tag|form|quarter`）。
- ⚠ **`tools/` を import しない**（独立性。設計 2-2節「候補と同じパーサ実装を共有しない」）。
  nearest-rank と丸めは同じ式を**ここで書き直して**持つ。
- ⚠ 照合は**1件でも違えば不一致**（初回の受入条件は許容幅なしの完全一致）。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

from src.market.fsds.parse import ParseResult, Submission

#: 受け付ける基準 JSON の形式（`tools/fsds_baseline.py` の `SCHEMA`）
BASELINE_SCHEMA = "fsds-baseline/1"

# 分布のうち文字列で比べる項目と、Decimal の値で比べる項目（計画 E4）
_DIST_TEXT_FIELDS: tuple[str, ...] = ("n", "pos", "neg", "zero", "nonzero_rate")
_DIST_DECIMAL_FIELDS: tuple[str, ...] = ("p10", "p50", "p90")
_COVERAGE_FIELDS: tuple[str, ...] = ("eligible_ciks", "covered", "rate")
# 代表ファクトの行で比べる項目。`expected` / `fsds_value` は Decimal の値で比べる
_REP_TEXT_FIELDS: tuple[str, ...] = ("tag", "end", "qtrs", "accn", "match")
_REP_DECIMAL_FIELDS: tuple[str, ...] = ("expected", "fsds_value")

# 欠落・余剰を示す文字列（GateMismatch の baseline / candidate に入れる）
_ABSENT = "<なし>"


class BaselineError(Exception):
    """基準 JSON を読めない・形式が違う（⚠ 照合せずに止める）。"""


def _nearest_rank(ordered: list[Decimal], percent: int) -> Decimal:
    """昇順の列から nearest-rank の分位点。`ceil(p × n)` 番目（1始まり・最小1）。

    ⚠ float を経由しないよう、百分率の整数で天井を計算する（基準生成器と同じ式）。
    """
    rank = max(1, -(-percent * len(ordered) // 100))
    return ordered[rank - 1]


def _distribution_of(values: list[Decimal]) -> dict[str, object]:
    """1セルの分布。基準 JSON の `distribution` の値と同じ形。

    ⚠ `nonzero_rate` は小数4桁・ROUND_HALF_UP の文字列、分位点は `str(Decimal)`。
    """
    if not values:
        raise ValueError("空の列に分布は無い")
    n = len(values)
    pos = sum(1 for v in values if v > 0)
    neg = sum(1 for v in values if v < 0)
    rate = (Decimal(pos + neg) / Decimal(n)).quantize(
        Decimal("0.0001"), rounding=ROUND_HALF_UP
    )
    ordered = sorted(values)
    return {
        "n": n,
        "nonzero_rate": str(rate),
        "pos": pos,
        "neg": neg,
        "zero": n - pos - neg,
        "p10": str(_nearest_rank(ordered, 10)),
        "p50": str(_nearest_rank(ordered, 50)),
        "p90": str(_nearest_rank(ordered, 90)),
    }


@dataclass
class CandidateStats:
    """候補の統計（計画 E2）。複数の四半期を `collect_stats` で積み上げる。

    ⚠ キーに四半期を含むので、四半期ごとの値は混ざらない。
    ⚠ 同じ四半期を2回積むと件数が倍になる（重複の検出は呼び出し側）。
    """

    accepted: dict[str, int] = field(default_factory=dict)
    dropped: dict[str, int] = field(default_factory=dict)
    values: dict[str, list[Decimal]] = field(default_factory=dict)
    covered_ciks: set[int] = field(default_factory=set)

    def distribution(self) -> dict[str, dict[str, object]]:
        """`tag|form|quarter` → 分布。`values` から都度作る。"""
        return {key: _distribution_of(vals) for key, vals in self.values.items()}


def collect_stats(
    quarter: str,
    subs: dict[str, Submission],
    result: ParseResult,
    into: CandidateStats,
) -> None:
    """1四半期のパーサ出力を `into` へ積む。

    - 採用・分布のキーは `tag|form|quarter`（form は `subs[fact.adsh].form`）。
    - 破棄のキーは `reason|tag|quarter`（`RowDropReason.value` と `dropped_by_tag` のタグ）。
    - 値は `Decimal(val) / Decimal(scale)`（7-3節の正規形から戻した実値）。
    ⚠ 採用行の adsh は必ず `subs` にある（無い行はパーサが `no_submission` で捨てる）。
    """
    for fact in result.facts:
        cell = f"{fact.tag}|{subs[fact.adsh].form}|{quarter}"
        into.accepted[cell] = into.accepted.get(cell, 0) + 1
        into.values.setdefault(cell, []).append(Decimal(fact.val) / Decimal(fact.scale))
        into.covered_ciks.add(fact.cik)
    for (reason, tag), count in result.dropped_by_tag.items():
        key = f"{reason.value}|{tag}|{quarter}"
        into.dropped[key] = into.dropped.get(key, 0) + count


def load_baseline(path: Path) -> dict[str, object]:
    """基準 JSON を読む。`schema` が `fsds-baseline/1` でなければ `BaselineError`。

    ⚠ 形式の違う基準で照合を始めない（キーの意味が違えば、一致も不一致も信用できない）。
    """
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BaselineError(f"基準 JSON を読めない: {path}（{exc}）") from exc
    if not isinstance(doc, dict):
        raise BaselineError(f"基準 JSON の最上位がオブジェクトでない: {path}")
    schema = doc.get("schema")
    if schema != BASELINE_SCHEMA:
        raise BaselineError(
            f"基準 JSON の形式が違う: {path}（期待 {BASELINE_SCHEMA!r}・実際 {schema!r}）"
        )
    return doc


@dataclass(frozen=True)
class GateMismatch:
    """照合で見つかった不一致1件。

    `kind` は照合の種類（`input_sha` / `accepted` / `dropped` / `distribution` /
    `coverage` / `representative_facts` / `baseline`。2回目以降は `key_added` /
    `key_removed` / `accn_changed` / `value_changed` / `cell_out_of_range` も）。
    欠落・余剰は `"<なし>"` で示す。

    後ろの5項目は2回目以降の照合（計画 B-4b の Task 2・4）で埋める任意項目。
    ⚠ 既定値つきで後ろに足したので、初回（B-4a）の4引数の呼び出しはそのまま使える。
    """

    kind: str
    key: str
    baseline: str
    candidate: str
    quarter: str = ""
    accepted_old: str = ""
    accepted_new: str = ""
    sha_old: str = ""
    sha_new: str = ""


#: 個別承認で解決できる不一致の種類（計画 B-4b の F5）。これ以外は承認できない。
APPROVABLE_KINDS: frozenset[str] = frozenset(
    {"key_added", "key_removed", "accn_changed", "value_changed", "cell_out_of_range"}
)


def canonical_line(m: GateMismatch) -> str:
    """不一致1件の正規形（`mismatches.jsonl` の1行・承認の束ねに使う。計画 B-4b の F7）。"""
    return json.dumps(asdict(m), sort_keys=True, ensure_ascii=False)


def mismatch_sha256(m: GateMismatch) -> str:
    """正規形の UTF-8 の SHA-256（16進64桁）。承認はこの値で不一致に束ねる。"""
    return hashlib.sha256(canonical_line(m).encode("utf-8")).hexdigest()


def _text(value: object) -> str:
    """比較・表示用の文字列。欠落は `"<なし>"`、JSON の null は `"None"`。"""
    return str(value)


def _same_decimal(baseline: object, candidate: object) -> bool:
    """Decimal の値として等しいか（計画 E4。`1.5E+3` と `1500` を一致扱い）。

    ⚠ どちらかが数として読めなければ、文字列の一致にだけ頼る（`None` 同士など）。
    """
    if baseline is None or candidate is None:
        return baseline is candidate
    try:
        return Decimal(str(baseline)) == Decimal(str(candidate))
    except InvalidOperation:
        return str(baseline) == str(candidate)


def _section(
    baseline: dict[str, object], name: str, out: list[GateMismatch]
) -> dict[str, object]:
    """基準の節を dict として取り出す。無い・形が違えば不一致を積んで空を返す。"""
    section = baseline.get(name)
    if isinstance(section, dict):
        return section
    out.append(GateMismatch("baseline", name, _text(section), "<dict が要る>"))
    return {}


def _compare_counts(
    kind: str,
    base: dict[str, object],
    cand: dict[str, int],
    out: list[GateMismatch],
) -> None:
    """件数の表を全キーで比べる（欠落・余剰・値）。"""
    for key in sorted(base.keys() | cand.keys()):
        b = _text(base[key]) if key in base else _ABSENT
        c = _text(cand[key]) if key in cand else _ABSENT
        if b != c:
            out.append(GateMismatch(kind, key, b, c))


def _compare_distribution(
    base: dict[str, object],
    cand: dict[str, dict[str, object]],
    out: list[GateMismatch],
) -> None:
    """分布を全キーで比べる。n 系は文字列、分位点は Decimal の値（計画 E4）。"""
    for key in sorted(base.keys() | cand.keys()):
        b_cell = base.get(key)
        c_cell = cand.get(key)
        if not isinstance(b_cell, dict) or c_cell is None:
            out.append(
                GateMismatch(
                    "distribution",
                    key,
                    _ABSENT if b_cell is None else _text(b_cell),
                    _ABSENT if c_cell is None else _text(c_cell),
                )
            )
            continue
        for name in _DIST_TEXT_FIELDS:
            b = _text(b_cell.get(name, _ABSENT))
            c = _text(c_cell.get(name, _ABSENT))
            if b != c:
                out.append(GateMismatch("distribution", f"{key}.{name}", b, c))
        for name in _DIST_DECIMAL_FIELDS:
            b_val = b_cell.get(name, _ABSENT)
            c_val = c_cell.get(name, _ABSENT)
            if not _same_decimal(b_val, c_val):
                out.append(
                    GateMismatch("distribution", f"{key}.{name}", _text(b_val), _text(c_val))
                )


def _compare_input_sha(
    base_inputs: dict[str, object],
    input_sha: dict[str, str],
    out: list[GateMismatch],
) -> None:
    """四半期ごとの zip の SHA-256 を比べる（四半期の欠落・余剰も不一致）。"""
    for quarter in sorted(base_inputs.keys() | input_sha.keys()):
        entry = base_inputs.get(quarter)
        if quarter not in base_inputs:
            b = _ABSENT
        elif isinstance(entry, dict):
            b = _text(entry.get("sha256", _ABSENT))
        else:
            b = _text(entry)
        c = input_sha.get(quarter, _ABSENT)
        if b != c:
            out.append(GateMismatch("input_sha", quarter, b, c))


def _compare_reps(
    base_reps: object,
    reps: list[dict[str, object]],
    out: list[GateMismatch],
) -> None:
    """代表ファクトを `cik` で対応づけて比べる。

    比べる項目は、基準の行の形（`representative_facts` の各行）のうち
    `tag, end, qtrs, accn, match` を文字列で、`expected, fsds_value` を Decimal の値で。
    ⚠ 行の並び順には頼らない（`cik` で引く）。`cik` の欠落・余剰・重複も不一致。
    """
    if not isinstance(base_reps, list):
        out.append(
            GateMismatch("baseline", "representative_facts", _text(base_reps), "<list が要る>")
        )
        return

    def by_cik(rows: list[object], side: str) -> dict[str, dict[str, object]]:
        indexed: dict[str, dict[str, object]] = {}
        for row in rows:
            if not isinstance(row, dict):
                out.append(GateMismatch("representative_facts", side, _text(row), "<dict が要る>"))
                continue
            cik = _text(row.get("cik"))
            if cik in indexed:
                out.append(GateMismatch("representative_facts", f"{cik}.重複", side, side))
            indexed[cik] = row
        return indexed

    base_by = by_cik(list(base_reps), "baseline")
    cand_by = by_cik(list(reps), "candidate")
    for cik in sorted(base_by.keys() | cand_by.keys()):
        b_row = base_by.get(cik)
        c_row = cand_by.get(cik)
        if b_row is None or c_row is None:
            out.append(
                GateMismatch(
                    "representative_facts",
                    cik,
                    _ABSENT if b_row is None else _text(b_row),
                    _ABSENT if c_row is None else _text(c_row),
                )
            )
            continue
        for name in _REP_TEXT_FIELDS:
            b = _text(b_row.get(name, _ABSENT))
            c = _text(c_row.get(name, _ABSENT))
            if b != c:
                out.append(GateMismatch("representative_facts", f"{cik}.{name}", b, c))
        for name in _REP_DECIMAL_FIELDS:
            b_val = b_row.get(name, _ABSENT)
            c_val = c_row.get(name, _ABSENT)
            if not _same_decimal(b_val, c_val):
                out.append(
                    GateMismatch(
                        "representative_facts", f"{cik}.{name}", _text(b_val), _text(c_val)
                    )
                )


def compare_initial(
    stats: CandidateStats,
    baseline: dict[str, object],
    *,
    input_sha: dict[str, str],
    coverage: dict[str, object],
    reps: list[dict[str, object]],
) -> list[GateMismatch]:
    """初回の受入条件（基準 JSON と完全一致）を照合する。空リストなら合格。

    比べるもの（計画 Task 3）:
    - `inputs[q].sha256` と `input_sha`（四半期の欠落・余剰も）
    - `accepted` / `dropped` の全キー（欠落・余剰・値）
    - `distribution` の `n, pos, neg, zero, nonzero_rate` は文字列、
      `p10, p50, p90` は `Decimal(基準) == 候補`（計画 E4）
    - `coverage` の `eligible_ciks, covered, rate`（文字列）
    - `representative_facts` の各行（`_compare_reps` の docstring）
    ⚠ 基準の節が無い・形が違う場合も不一致（`kind="baseline"`）として返す（黙って飛ばさない）。
    """
    out: list[GateMismatch] = []

    _compare_input_sha(_section(baseline, "inputs", out), input_sha, out)

    base_accepted = _section(baseline, "accepted", out)
    _compare_counts("accepted", base_accepted, stats.accepted, out)
    base_dropped = _section(baseline, "dropped", out)
    _compare_counts("dropped", base_dropped, stats.dropped, out)

    _compare_distribution(
        _section(baseline, "distribution", out), stats.distribution(), out
    )

    base_cov = _section(baseline, "coverage", out)
    for name in _COVERAGE_FIELDS:
        b = _text(base_cov.get(name, _ABSENT))
        c = _text(coverage.get(name, _ABSENT))
        if b != c:
            out.append(GateMismatch("coverage", name, b, c))

    _compare_reps(baseline.get("representative_facts"), reps, out)
    return out
