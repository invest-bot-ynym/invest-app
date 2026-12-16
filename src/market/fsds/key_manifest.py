"""キー台帳（計画 B-4b の Task 2）。

計画 `docs/plans/2026-09-23-b4b-rerun-gate.md` の F2・F5。
設計 `docs/specs/2026-09-19-db-swap-design.md` 2-2節 5-1（キーの出入り・採用 accn・実値）。

- 取り込み時にパーサ出力を**四半期つき**で SQLite へ書き残す（`financial_facts` は
  四半期を持たないので、本番 DB からは重複集合を切り出せない。F2）。
- 2回目の取り込みでは、前回と今回の台帳を `ATTACH` して overlap の四半期だけを
  `EXCEPT` / `JOIN` で比べる。⚠ **約200万行あるので Python の集合に載せない**（F5）。
- ⚠ **同じキーが2回入ったら止める**（`ManifestError`。F5 の最後の注意）。
- ⚠ **前回の台帳は読み取り専用で開く**（`file:...?mode=ro`）。
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime
from decimal import Decimal
from math import gcd
from pathlib import Path

from src.market.fsds.gate import GateMismatch
from src.market.fsds.parse import Submission
from src.market.fsds.rows import FsdsFact
from src.scoring.point_in_time import CandidateFact, SelectionStatus, select_fact

# 欠落側を示す文字列（gate.py の照合と同じ表記）
_ABSENT = "<なし>"

# 採用 accn の比較で使う基準時刻（全候補を見る。select_fact は naive を要求する）
_AS_OF_ALL = datetime(9999, 12, 31)

_SCHEMA = """
CREATE TABLE quarters (quarter TEXT PRIMARY KEY, sha256 TEXT NOT NULL);
CREATE TABLE facts (
  quarter TEXT NOT NULL, cik INTEGER NOT NULL, tag TEXT NOT NULL, "end" TEXT NOT NULL,
  qtrs INTEGER NOT NULL, accn TEXT NOT NULL, unit TEXT NOT NULL, form TEXT NOT NULL,
  accepted TEXT, num INTEGER NOT NULL, den INTEGER NOT NULL,
  PRIMARY KEY (cik, tag, "end", qtrs, accn));
"""

# 1行の列（取り出しの順序。_Row の添字と対応する）
_COLS = 'quarter, cik, tag, "end", qtrs, accn, unit, form, accepted, num, den'
_KEY_COLS = 'cik, tag, "end", qtrs, accn'

_Row = tuple[str, int, str, str, int, str, str, str, str | None, int, int]


class ManifestError(Exception):
    """キー台帳を書けない・読めない・前提（キーの一意性）が崩れた。"""


def _ro_uri(path: Path) -> str:
    """読み取り専用で開く URI（`file:...?mode=ro`）。"""
    return f"{path.resolve().as_uri()}?mode=ro"


def _open_ro(path: Path) -> sqlite3.Connection:
    """台帳を読み取り専用で開く。開けなければ `ManifestError`。"""
    try:
        return sqlite3.connect(_ro_uri(path), uri=True)
    except sqlite3.Error as exc:
        raise ManifestError(f"キー台帳を開けません: {path}: {exc}") from exc


class ManifestWriter:
    """キー台帳の書き出し。四半期ごとに `add_quarter` し、最後に `close` する。"""

    def __init__(self, path: Path) -> None:
        if path.exists():
            raise ManifestError(f"キー台帳が既に在ります（上書きしない）: {path}")
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path)
        try:
            self._conn.executescript(_SCHEMA)
        except sqlite3.Error:
            self._conn.close()
            raise

    def add_quarter(
        self,
        quarter: str,
        sha256: str,
        subs: dict[str, Submission],
        facts: list[FsdsFact],
    ) -> None:
        """1四半期ぶんを書く。1四半期＝1トランザクション（失敗したらその四半期は残らない）。

        - `num/den` は `val/scale` を `gcd` で既約化したもの（`scale` は正）。
        - `form` / `accepted` は `subs[fact.adsh]` から取る（`accepted` は naive UTC の ISO 文字列）。
        ⚠ us-gaap 以外のタクソノミ・`subs` に無い adsh・正でない `scale` は `ManifestError`。
        ⚠ 同じ四半期・同じキーの二重登録は `ManifestError`（主キー違反を包む）。
        """
        rows: list[_Row] = []
        for fact in facts:
            if fact.taxonomy != "us-gaap":
                raise ManifestError(
                    f"us-gaap 以外のタクソノミは台帳に持たない前提です: "
                    f"{fact.taxonomy} {fact.adsh} {fact.tag}"
                )
            sub = subs.get(fact.adsh)
            if sub is None:
                raise ManifestError(f"提出メタに無い adsh です: {fact.adsh}")
            if fact.scale <= 0:
                raise ManifestError(f"scale が正ではありません: {fact.adsh} {fact.tag}")
            g = gcd(abs(fact.val), fact.scale) or 1
            rows.append(
                (
                    quarter,
                    fact.cik,
                    fact.tag,
                    fact.end.isoformat(),
                    fact.qtrs,
                    fact.adsh,
                    fact.unit,
                    sub.form,
                    sub.accepted.isoformat() if sub.accepted is not None else None,
                    fact.val // g,
                    fact.scale // g,
                )
            )
        try:
            with self._conn:
                self._conn.execute(
                    "INSERT INTO quarters (quarter, sha256) VALUES (?, ?)", (quarter, sha256)
                )
                self._conn.executemany(
                    f"INSERT INTO facts ({_COLS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    rows,
                )
        except sqlite3.IntegrityError as exc:
            raise ManifestError(
                f"キー台帳に同じキーが2回入りました（前提が崩れています）: {quarter}: {exc}"
            ) from exc

    def close(self) -> None:
        """commit して閉じる。"""
        try:
            self._conn.commit()
        finally:
            self._conn.close()


def manifest_quarters(path: Path) -> dict[str, str]:
    """台帳の四半期 -> 入力 zip の SHA-256（読み取り専用で開く）。"""
    conn = _open_ro(path)
    try:
        rows = conn.execute("SELECT quarter, sha256 FROM quarters").fetchall()
    except sqlite3.Error as exc:
        raise ManifestError(f"キー台帳を読めません: {path}: {exc}") from exc
    finally:
        conn.close()
    return {str(q): str(s) for q, s in rows}


def _value_text(num: int, den: int) -> str:
    return str(Decimal(num) / Decimal(den))


def _row_key(row: _Row) -> str:
    return f"{row[1]}|{row[2]}|{row[3]}|{row[4]}|{row[5]}"


def _logical_key(row: _Row) -> tuple[int, str, str, int]:
    return (row[1], row[2], row[3], row[4])


def _candidate(row: _Row) -> CandidateFact:
    accepted = row[8]
    return CandidateFact(
        tag=row[2],
        unit=row[6],
        start=None,
        end=date.fromisoformat(row[3]),
        val=row[9],
        scale=row[10],
        accn=row[5],
        qtrs=row[4],
        form=row[7],
        acceptance=datetime.fromisoformat(accepted) if accepted is not None else None,
    )


def _selected_row(rows: list[_Row]) -> tuple[str, _Row | None]:
    """両側の比較値（`SELECTED` なら accn、それ以外は状態名）と、採用された行。"""
    selection = select_fact([_candidate(r) for r in rows], as_of=_AS_OF_ALL)
    if selection.status is SelectionStatus.SELECTED and selection.fact is not None:
        accn = selection.fact.accn
        # 採用行は accn で一意に決まる（論理キー＋accn が主キー）
        return accn, next(r for r in rows if r[5] == accn)
    return selection.status.name, None


def diff_overlap(prev: Path, cur: Path, overlap: set[str]) -> list[GateMismatch]:
    """F5 の上3行（キーの出入り・同じキーの実値・採用 accn）。

    結果は kind, key の順にソートして決定的にする。
    ⚠ overlap の四半期がどちらかの台帳に無ければ `ManifestError`（全行が出入りに見えるのを防ぐ）。
    """
    if not overlap:
        return []
    quarters = sorted(overlap)
    old_sha = manifest_quarters(prev)
    new_sha = manifest_quarters(cur)
    for q in quarters:
        if q not in old_sha or q not in new_sha:
            raise ManifestError(f"overlap の四半期が台帳に在りません: {q}")

    marks = ", ".join("?" for _ in quarters)
    conn = _open_ro(cur)
    try:
        conn.execute("ATTACH DATABASE ? AS prev", (_ro_uri(prev),))
        return _diff(conn, quarters, marks, old_sha, new_sha)
    except sqlite3.Error as exc:
        raise ManifestError(f"キー台帳の比較に失敗しました: {exc}") from exc
    finally:
        conn.close()


def _diff(
    conn: sqlite3.Connection,
    quarters: list[str],
    marks: str,
    old_sha: dict[str, str],
    new_sha: dict[str, str],
) -> list[GateMismatch]:
    out: list[GateMismatch] = []
    touched: set[tuple[int, str, str, int]] = set()

    # キーの出入り: overlap に絞った (cik, tag, end, qtrs, accn) の EXCEPT
    def only_in(side: str, other: str) -> list[_Row]:
        sql = (
            f"SELECT {_COLS} FROM {side}.facts WHERE quarter IN ({marks}) "
            f"AND ({_KEY_COLS}) IN ("
            f"SELECT {_KEY_COLS} FROM {side}.facts WHERE quarter IN ({marks}) "
            f"EXCEPT SELECT {_KEY_COLS} FROM {other}.facts WHERE quarter IN ({marks}))"
        )
        return conn.execute(sql, quarters * 3).fetchall()

    for row in only_in("main", "prev"):
        touched.add(_logical_key(row))
        out.append(
            GateMismatch(
                "key_added",
                _row_key(row),
                _ABSENT,
                _value_text(row[9], row[10]),
                quarter=row[0],
                accepted_new=row[8] or "",
                sha_new=new_sha[row[0]],
            )
        )
    for row in only_in("prev", "main"):
        touched.add(_logical_key(row))
        out.append(
            GateMismatch(
                "key_removed",
                _row_key(row),
                _value_text(row[9], row[10]),
                _ABSENT,
                quarter=row[0],
                accepted_old=row[8] or "",
                sha_old=old_sha[row[0]],
            )
        )

    # 同じキーの実値: 既約化済みなので (num, den) の不一致がそのまま実値の不一致
    sql = (
        "SELECT c.quarter, c.cik, c.tag, c.\"end\", c.qtrs, c.accn, "
        "c.accepted, c.num, c.den, p.quarter, p.accepted, p.num, p.den "
        "FROM main.facts c JOIN prev.facts p "
        "ON c.cik = p.cik AND c.tag = p.tag AND c.\"end\" = p.\"end\" "
        "AND c.qtrs = p.qtrs AND c.accn = p.accn "
        f"WHERE c.quarter IN ({marks}) AND p.quarter IN ({marks}) "
        "AND (c.num != p.num OR c.den != p.den)"
    )
    for (
        q_new, cik, tag, end, qtrs, accn, acc_new, num_new, den_new,
        q_old, acc_old, num_old, den_old,
    ) in conn.execute(sql, quarters * 2):
        touched.add((cik, tag, end, qtrs))
        out.append(
            GateMismatch(
                "value_changed",
                f"{cik}|{tag}|{end}|{qtrs}|{accn}",
                _value_text(num_old, den_old),
                _value_text(num_new, den_new),
                quarter=q_new,
                accepted_old=acc_old or "",
                accepted_new=acc_new or "",
                sha_old=old_sha[q_old],
                sha_new=new_sha[q_new],
            )
        )

    # 採用 accn: 上で触れた論理キーだけ、両側の overlap 行で select_fact を回す
    rows_sql = (
        f"SELECT {_COLS} FROM {{side}}.facts WHERE cik = ? AND tag = ? AND \"end\" = ? "
        f"AND qtrs = ? AND quarter IN ({marks})"
    )
    for lkey in sorted(touched):
        old_rows = conn.execute(rows_sql.format(side="prev"), (*lkey, *quarters)).fetchall()
        new_rows = conn.execute(rows_sql.format(side="main"), (*lkey, *quarters)).fetchall()
        # 片側に行が1つも無い＝論理キーごとの出入り。key_added / key_removed が既に
        # 列挙しているので、二重計上しない（監督裁定）。
        # ⚠ 行はあるのに採用できない（form 対象外・accepted が NULL 等）変化は出す
        if not old_rows or not new_rows:
            continue
        old_val, old_sel = _selected_row(old_rows)
        new_val, new_sel = _selected_row(new_rows)
        if old_val == new_val:
            continue
        # quarter は今回側の採用行の四半期（無ければ前回側）
        quarter = new_sel[0] if new_sel is not None else (old_sel[0] if old_sel else "")
        out.append(
            GateMismatch(
                "accn_changed",
                f"{lkey[0]}|{lkey[1]}|{lkey[2]}|{lkey[3]}",
                old_val,
                new_val,
                quarter=quarter,
                accepted_old=(old_sel[8] or "") if old_sel is not None else "",
                accepted_new=(new_sel[8] or "") if new_sel is not None else "",
                sha_old=old_sha[old_sel[0]] if old_sel is not None else "",
                sha_new=new_sha[new_sel[0]] if new_sel is not None else "",
            )
        )

    out.sort(key=lambda m: (m.kind, m.key))
    return out
