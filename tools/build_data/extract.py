"""`market.db` から公開データ（core と facts の 64 分割と manifest）を作る（P3 Task 4。判断 16・17）。

    out/data/manifest.json
    out/data/<data_id>/core.db.gz
    out/data/<data_id>/facts-00.db.gz … facts-63.db.gz

- core: 許可リスト `CORE_TABLES` の表と列だけ（公開中の run と、その run の点数だけ）
- facts: 許可リスト `FACTS_TABLES` の表と列だけ。CIK で 64 個に分ける（`public_data.facts_part`）
- `data_id`: ファイル名と sha256 の一覧（名前の順）の sha256 の先頭 16 桁。gzip は `mtime=0`
  なので、中身が同じなら同じ値

⚠ M1: 公開中の run が株価つき（`price_as_of` が空でない・価格の軸が空でない行がある）なら止まる。
作った各ファイルは、書く前（メモリの中）と、書いた後（木ごと・manifest との照合を含む）の 2 回、
許可リストの検査に通す。元の DB は読み取り専用で開く。
"""

from __future__ import annotations

import gzip
import hashlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from src.market.public_data import (
    CORE_FILE,
    FACTS_PARTS,
    MANIFEST_FILE,
    compute_data_id,
    facts_file_name,
    facts_part,
)
from src.market.score_overlay import published_rows, rows_sha256
from tools.build_data import allowlist
from tools.build_data.allowlist import MANIFEST_FORMAT


@dataclass(frozen=True)
class PublicData:
    data_id: str
    data_dir: Path
    manifest_path: Path
    manifest: dict[str, Any]


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _ro_uri(path: Path) -> str:
    return f"{path.resolve().as_uri()}?mode=ro"


def _column_types(conn: sqlite3.Connection, table: str) -> dict[str, str]:
    return {r[1]: r[2] for r in conn.execute(f"PRAGMA src.table_info({_q(table)})")}


def _create_like(conn: sqlite3.Connection, table: str, columns: list[str]) -> None:
    types = _column_types(conn, table)
    missing = [c for c in columns if c not in types]
    if missing:
        raise ValueError(f"{table} に無い列: {missing}")
    cols = ", ".join(f"{_q(c)} {types[c]}" for c in columns)
    conn.execute(f"CREATE TABLE main.{_q(table)} ({cols})")


def _new_work_db(market_db: Path) -> sqlite3.Connection:
    """メモリの中の作業用 DB に、元の DB を読み取り専用で `src` として付ける。"""
    conn = sqlite3.connect(":memory:", uri=True)
    conn.execute("ATTACH DATABASE ? AS src", (_ro_uri(market_db),))
    return conn


def _finish(conn: sqlite3.Connection) -> bytes:
    """コミットして `src` を外し、VACUUM して、SQLite のバイト列にする。"""
    conn.commit()
    conn.execute("DETACH DATABASE src")
    conn.execute("VACUUM")
    data = conn.serialize()
    conn.close()
    return data


def _build_core(market_db: Path) -> bytes:
    conn = _new_work_db(market_db)
    for table, columns in allowlist.CORE_TABLES.items():
        _create_like(conn, table, columns)
        cols = ", ".join(_q(c) for c in columns)
        where = allowlist.CORE_ROW_FILTERS.get(table)
        sql = f"INSERT INTO main.{_q(table)} ({cols}) SELECT {cols} FROM src.{_q(table)}"
        # 行の並びを決める（元の DB の物理の並びに頼らない。同じ中身なら同じバイト列）
        conn.execute(sql + (f" WHERE {where}" if where else "") + " ORDER BY id")
    return _finish(conn)


def _facts_ciks(market_db: Path) -> list[int]:
    """facts の 3 表に出てくる CIK の全部。"""
    conn = sqlite3.connect(_ro_uri(market_db), uri=True)
    try:
        ciks: set[int] = set()
        for table in allowlist.FACTS_TABLES:
            ciks.update(r[0] for r in conn.execute(f"SELECT DISTINCT cik FROM {_q(table)}"))
    finally:
        conn.close()
    return sorted(ciks)


def _build_facts_part(market_db: Path, ciks: list[int]) -> bytes:
    """`ciks`（1 つの分割に入る CIK）の行だけの facts。"""
    conn = _new_work_db(market_db)
    conn.execute("CREATE TEMP TABLE part_ciks (cik INTEGER PRIMARY KEY)")
    conn.executemany("INSERT INTO temp.part_ciks (cik) VALUES (?)", [(cik,) for cik in ciks])
    for table, columns in allowlist.FACTS_TABLES.items():
        _create_like(conn, table, columns)
        cols = ", ".join(_q(c) for c in columns)
        conn.execute(
            f"INSERT INTO main.{_q(table)} ({cols}) SELECT {cols} FROM src.{_q(table)}"
            " WHERE cik IN (SELECT cik FROM temp.part_ciks) ORDER BY id"
        )
    return _finish(conn)


def _gzip(raw: bytes) -> bytes:
    return gzip.compress(raw, compresslevel=9, mtime=0)


def _table_names(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def _read_market_facts(market_db: Path) -> dict[str, Any]:
    """manifest に入れる、market.db に書かれている値（版・取り込みの済んだ日・解消していない提出）。"""
    conn = sqlite3.connect(_ro_uri(market_db), uri=True)
    try:
        names = _table_names(conn)
        if "alembic_version" not in names:
            raise ValueError("alembic_version が無く、market の版が分からない")
        versions = sorted(str(r[0]) for r in conn.execute("SELECT version_num FROM alembic_version"))
        if not versions:
            raise ValueError("alembic_version が空で、market の版が分からない")
        # 毎日の取り込みの表（m0002）がまだ無い DB では、取り込みの済んだ日は null、解消していない提出は空
        sec_through: str | None = None
        if "sec_daily_state" in names:
            row = conn.execute("SELECT through FROM sec_daily_state ORDER BY id LIMIT 1").fetchone()
            if row is not None and row[0] is not None:
                sec_through = date.fromisoformat(str(row[0])[:10]).isoformat()
        quarantined: list[dict[str, Any]] = []
        if "sec_daily_filings" in names:
            quarantined = [
                {
                    "cik": cik,
                    "accn": accn,
                    "form": form,
                    "filed": None if filed is None else str(filed)[:10],
                    "reason": "" if reason is None else str(reason),
                }
                for cik, accn, form, filed, reason in conn.execute(
                    "SELECT cik, accn, form, filed, reason FROM sec_daily_filings"
                    " WHERE status = 'quarantined' ORDER BY cik, accn"
                )
            ]
    finally:
        conn.close()
    return {
        "schema_head": ",".join(versions),
        "sec_through": sec_through,
        "quarantined": quarantined,
    }


def _published_rows_sha256(market_db: Path) -> str:
    """公開中の run の行の `rows_sha256`（score-overlay の ① が照らす値）。"""
    uri = _ro_uri(market_db)
    engine = create_engine("sqlite://", creator=lambda: sqlite3.connect(uri, uri=True))
    try:
        with Session(engine) as session:
            rows = published_rows(session)
    finally:
        engine.dispose()
    if not rows:
        raise ValueError("公開中の採点がない")
    return rows_sha256(rows)


def _built_at(now: datetime) -> str:
    if now.tzinfo is not None:
        now = now.astimezone(UTC).replace(tzinfo=None)
    return now.isoformat(timespec="seconds")


def build_public_data(market_db: Path, out: Path, *, now: datetime) -> PublicData:
    """`market_db` から公開データを `out/data/` に作る（`out` はまだ無いパス）。

    公開中の run が株価つきなら `ValueError`（何も作らない。M1）。作った木は `check_public_tree` に通す。
    """
    if out.exists():
        raise FileExistsError(out)
    # 元の DB に株価つきの印があれば、何も作らずに止まる（公開中の run だけを見る。控え・キャッシュの
    # 全 run の検査は `assert_unpriced` の既定）
    allowlist.assert_unpriced(market_db, published_only=True)
    base_rows_sha256 = _published_rows_sha256(market_db)
    facts = _read_market_facts(market_db)

    blobs: dict[str, bytes] = {}
    core = _build_core(market_db)
    allowlist.check_db_bytes(core, allowlist.CORE_TABLES, CORE_FILE, unpriced=True)
    blobs[CORE_FILE] = _gzip(core)

    by_part: dict[int, list[int]] = {part: [] for part in range(FACTS_PARTS)}
    for cik in _facts_ciks(market_db):
        by_part[facts_part(cik)].append(cik)
    for part in range(FACTS_PARTS):
        raw = _build_facts_part(market_db, by_part[part])
        name = facts_file_name(part)
        allowlist.check_db_bytes(raw, allowlist.FACTS_TABLES, name, unpriced=False)
        blobs[name] = _gzip(raw)

    digests = {name: hashlib.sha256(body).hexdigest() for name, body in blobs.items()}
    data_id = compute_data_id(digests)
    manifest: dict[str, Any] = {
        "format": MANIFEST_FORMAT,
        "data_id": data_id,
        "built_at": _built_at(now),
        "sec_through": facts["sec_through"],
        "schema_head": facts["schema_head"],
        "base_rows_sha256": base_rows_sha256,
        "parts": FACTS_PARTS,
        "files": {
            name: {"sha256": digests[name], "bytes": len(blobs[name])} for name in sorted(blobs)
        },
        "quarantined": facts["quarantined"],
    }

    data_dir = out / "data" / data_id
    data_dir.mkdir(parents=True, exist_ok=False)
    for name, body in blobs.items():
        (data_dir / name).write_bytes(body)
    manifest_path = out / "data" / MANIFEST_FILE
    manifest_path.write_bytes(
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    )
    allowlist.check_public_tree(out)
    return PublicData(
        data_id=data_id, data_dir=data_dir, manifest_path=manifest_path, manifest=manifest
    )
