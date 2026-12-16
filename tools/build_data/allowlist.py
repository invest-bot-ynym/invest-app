"""公開してよい表・列の許可リストと、外へ出す前の検査（P3 Task 4。不変条件 M1）。

置き場①（`gh-pages`）・成果物・キャッシュ・Release のどれも、送る直前に、**実際に送るファイルそのもの**を
ここの検査に通す。外れたら `ValueError`（送らない）。

- 許可リスト: `CORE_TABLES`・`FACTS_TABLES`（公開データ）と `MARKET_TABLES`（控えとキャッシュに入れてよい market の表）
- 表と列の検査: `check_db_allowlist`（SQLite の 1 ファイル）
- 株価つきの行の検査: `assert_unpriced`（表と列の検査では見えない、株価つきの採点の行を止める）
- 木の検査: `check_public_tree`（置き場①の `data/`）・`check_site_tree`（アプリの一式）

⚠ メッセージに行の値は入れない（表・列・件数・ファイル名だけ）。
⚠ 標準ライブラリ（と `src.market.public_data`）だけを import する。Actions の置き場へ書く手順が使う。
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import re
import sqlite3
import zlib
from collections.abc import Mapping
from pathlib import Path

from src.market.public_data import (
    CORE_FILE,
    DATA_ID_LENGTH,
    FACTS_PARTS,
    MANIFEST_FILE,
    compute_data_id,
    facts_file_name,
)

# core の許可リスト（表 → 列）。ここに無い表・列は切り出しに出さない
CORE_TABLES: dict[str, list[str]] = {
    "securities": [
        "id", "symbol", "cik", "name", "exchange", "is_etf", "is_test_issue",
        "financial_status", "eligibility", "reason", "updated_at",
    ],
    "screening_runs": [
        "id", "as_of", "status", "rule_version", "started_at", "finished_at", "note",
        "price_run_id", "price_as_of",
    ],
    "screening_scores": [
        "id", "run_id", "security_id", "cik", "symbol", "name", "score_kind", "status", "final",
        "base_exact", "risk_total", "growth_score", "profitability_score", "soundness_score",
        "valuation_score", "technical_score", "insufficient_axes", "not_acquired_axes",
        "out_of_scope_axes", "computed_at",
    ],
}  # fmt: skip
# 行の絞り（公開済みの run と、その run の点数だけ）
CORE_ROW_FILTERS: dict[str, str] = {
    "screening_runs": "status = 'published'",
    "screening_scores": "run_id IN (SELECT id FROM src.screening_runs WHERE status = 'published')",
}
FACTS_TABLES: dict[str, list[str]] = {
    "financial_facts": [
        "id", "cik", "taxonomy", "tag", "unit", "start", "end", "qtrs", "val", "scale", "accn",
        "fetched_at",
    ],
    "submission_meta": [
        "id", "cik", "accn", "form", "filing_date", "acceptance_datetime", "report_date",
        "is_amendment", "fetched_at", "filing_fy", "filing_fp", "fye", "metadata_source", "items",
        "items_source",
    ],
    "shares_outstanding_facts": ["id", "cik", "accn", "end", "filed", "form", "val", "fetched_at"],
}  # fmt: skip
# 公開データ全体（core と facts）の表 → 列
PUBLIC_TABLES: dict[str, list[str]] = {**CORE_TABLES, **FACTS_TABLES}

# 控えとキャッシュに入れてよい market の表（今の market.db の全部。`prices`・personal の表は入らない）。
# ⚠ 表や列を足す移行（m0002 など）を入れたら、ここも同じ作業で足す
# （`test_market_tables_match_migrated_schema` が、head まで上げた DB と食い違えば落ちる）
MARKET_TABLES: dict[str, list[str]] = {
    "alembic_version": ["version_num"],
    "securities": CORE_TABLES["securities"],
    "financial_facts": FACTS_TABLES["financial_facts"],
    "submission_meta": FACTS_TABLES["submission_meta"],
    "screening_runs": CORE_TABLES["screening_runs"],
    "screening_scores": CORE_TABLES["screening_scores"],
    "score_adoptions": [
        "id", "run_id", "security_id", "metric", "tag", "unit", "accn", "start", "end", "qtrs",
        "acceptance",
    ],
    "shares_outstanding_facts": FACTS_TABLES["shares_outstanding_facts"],
    # m0002（毎日の決算の取り込みの記録。公開の CORE・FACTS には入れない）。検疫は manifest に別に載せる
    "sec_daily_state": ["id", "through"],
    "sec_daily_filings": [
        "accn", "cik", "form", "filed", "accepted", "status", "reason", "processed_at",
    ],
    "sec_shares_state": ["cik", "status", "failures", "tried_at"],
}  # fmt: skip

# 公開の場所のどのファイルにも入ってはいけない表の名前（personal と prices のスキーマの表）。
# `test_forbidden_tables_cover_personal_and_prices_models` が、モデルの表との食い違いを止める
FORBIDDEN_TABLES: tuple[str, ...] = (
    "ai_service_links",
    "alembic_version_personal",
    "analysis_answers",
    "analysis_prompts",
    "app_settings",
    "applied_operations",
    "dividends",
    "earnings_dates",
    "instruments",
    "price_api_calls",
    "price_bars",
    "price_fetch_runs",
    "price_selections",
    "rotation_snapshots",
    "rule_changes",
)
# ファイルの中身（生のバイト列）で探す名前。`_` を含む名前だけ（`dividends` などの普通の単語は、
# 銘柄の理由の文などに入りうるので、ここでは探さず、表の名前の検査〔sqlite_master〕で止める）
_RAW_FORBIDDEN_RE = re.compile(
    rb"(?<![A-Za-z0-9_])("
    + b"|".join(name.encode("ascii") for name in FORBIDDEN_TABLES if "_" in name)
    + rb")(?![A-Za-z0-9_])"
)

# 解いた後の大きさの上限（圧縮爆弾を避ける）
MAX_DB_BYTES = 256 * 1024 * 1024
MAX_MANIFEST_BYTES = 4 * 1024 * 1024
MANIFEST_FORMAT = 1
_SQLITE_MAGIC = b"SQLite format 3\x00"
_GZIP_MAGIC = b"\x1f\x8b"
_DATA_ID_RE = re.compile(rf"[0-9a-f]{{{DATA_ID_LENGTH}}}")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_FACTS_FILE_RE = re.compile(r"facts-([0-9]{2})\.db\.gz")
_MANIFEST_KEYS = frozenset(
    {
        "format", "data_id", "built_at", "sec_through", "schema_head", "base_rows_sha256",
        "parts", "files", "quarantined",
    }
)  # fmt: skip
EXPECTED_FILES: tuple[str, ...] = (CORE_FILE, *(facts_file_name(i) for i in range(FACTS_PARTS)))

# アプリの一式に入る確認用の 2 つの DB（`tools/build_web/bundle.py` の `CHECK_MARKET`・`CHECK_PERSONAL`）。
# パスが `b/<16 桁の 16 進>/data/<名前>` に完全に一致するものだけを、専用の条件で照らす
# （名前を変えたもの・ほかの場所のものは、ほかのファイルと同じく `PUBLIC_TABLES` で照らす）
_CHECK_MARKET_RE = re.compile(r"b/[0-9a-f]{16}/data/check-market\.db")
_CHECK_PERSONAL_RE = re.compile(r"b/[0-9a-f]{16}/data/check-personal\.db")

# 確認用の market が架空のデータだと見なす印の閾値。**`tools/build_web/fake_data.py` の `_CIK_BASE`
# （9_100_000）がこの値以上であること**を `test_fake_cik_base_is_above_the_threshold` が確かめる
# （片方だけ変えると試験が落ちる）。本物の SEC の CIK は 9_000_000 より小さい。
# ⚠ この値を `fake_data` から import しない（標準ライブラリだけの決まり。Actions の置き場へ書く手順が使う）
FAKE_CIK_MIN = 9_000_000
FAKE_MAX_SECURITIES = 100

# personal.db にある表（`alembic_personal/` が head まで作る表と、版の表）。確認用の空の personal の
# 表の名前は、この中だけ。`test_personal_tables_match_models_and_migrated_schema` が食い違いを止める
PERSONAL_TABLES: frozenset[str] = frozenset(
    {
        "ai_service_links",
        "alembic_version_personal",
        "analysis_answers",
        "analysis_prompts",
        "app_settings",
        "applied_operations",
        "dividends",
        "earnings_dates",
        "instruments",
        "rotation_snapshots",
        "rule_changes",
    }
)
_PERSONAL_VERSION_TABLE = "alembic_version_personal"
_PERSONAL_VERSION_RE = re.compile(r"p[0-9]{4}")


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


# ---------------------------------------------------------------------------
# SQLite 1 つの検査
# ---------------------------------------------------------------------------


def _check_connection(conn: sqlite3.Connection, allowed: Mapping[str, list[str]], label: str) -> None:
    """接続した DB の表・列が許可リストの中だけかを確かめる。外れていれば ValueError。"""
    try:
        objects = conn.execute(
            "SELECT type, name, tbl_name FROM sqlite_master WHERE name NOT LIKE 'sqlite\\_%' ESCAPE '\\'"
        ).fetchall()
    except sqlite3.DatabaseError:
        raise ValueError(f"{label} が SQLite として開けない") from None
    tables = [name for kind, name, _ in objects if kind == "table"]
    named = {value for _, name, tbl in objects for value in (name, tbl)}
    forbidden = sorted(named & set(FORBIDDEN_TABLES))
    if forbidden:
        raise ValueError(f"{label} に株価・個人データの表の名前がある: {forbidden}")
    extra = [t for t in tables if t not in allowed]
    if extra:
        raise ValueError(f"{label} に許可リストに無い表: {extra}")
    # 表の上の索引は許す。ビュー・トリガーは、別の表の中身を読めるので許さない
    other = [(kind, name) for kind, name, tbl in objects if kind != "table" and (kind != "index" or tbl not in allowed)]
    if other:
        raise ValueError(f"{label} に許可リストに無いもの（ビュー・トリガーなど）: {[name for _, name in other]}")
    for table in tables:
        # table_info は生成列・隠し列を返さない。table_xinfo で全部の列を見る
        columns = [r[1] for r in conn.execute(f"PRAGMA table_xinfo({_q(table)})")]
        extra_columns = [c for c in columns if c not in allowed[table]]
        if extra_columns:
            raise ValueError(f"{label} の {table} の許可リストに無い列: {extra_columns}")


def _priced_problems(conn: sqlite3.Connection, *, published_only: bool) -> list[str]:
    """株価つきの採点の印を数える（件数だけ。値は返さない）。確かめられなければ ValueError。"""
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if not {"screening_runs", "screening_scores"} <= names:
        raise ValueError(
            "screening_runs・screening_scores が無く、株価つきの採点が無いことを確かめられない"
        )
    runs = "status = 'published'" if published_only else "1 = 1"
    problems = []
    priced_runs = conn.execute(
        f"SELECT count(*) FROM screening_runs WHERE {runs} AND price_as_of IS NOT NULL"
    ).fetchone()[0]
    if priced_runs:
        problems.append(f"screening_runs.price_as_of が空でない run が {priced_runs} 件")
    # 既定（published_only=False）は screening_scores の全行を直接見る
    # （対応する screening_runs が無い行も、株価つきなら止める）
    scope = (
        f" AND run_id IN (SELECT id FROM screening_runs WHERE {runs})" if published_only else ""
    )
    priced_rows = conn.execute(
        "SELECT count(*) FROM screening_scores"
        f" WHERE (valuation_score IS NOT NULL OR technical_score IS NOT NULL){scope}"
    ).fetchone()[0]
    if priced_rows:
        problems.append(
            f"価格の軸（valuation_score・technical_score）が空でない行が {priced_rows} 件"
        )
    return problems


def _raise_if_priced(conn: sqlite3.Connection, label: str, *, published_only: bool) -> None:
    problems = _priced_problems(conn, published_only=published_only)
    if problems:
        raise ValueError(f"{label} に株価つきの採点がある（M1）: " + "・".join(problems))


def _open_ro(db: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)


def check_db_allowlist(db: Path, allowed: Mapping[str, list[str]]) -> None:
    """SQLite のファイルの表と列が `allowed`（表 → 列）の中だけかを確かめる。外れていれば ValueError。"""
    conn = _open_ro(db)
    try:
        _check_connection(conn, allowed, str(db.name))
    finally:
        conn.close()


def assert_unpriced(market_db: Path, *, published_only: bool = False) -> None:
    """採点の run に株価つきの印が無いことを確かめる。あれば ValueError（件数だけを出す）。

    既定は**全部の採点 run**: `price_as_of` が NULL で、価格の 2 軸（`valuation_score`・
    `technical_score`）が全行 NULL。キャッシュ・控え・切り出しに渡す前に通す
    （表と列の検査では見えない、株価つきの行を止める）。`published_only` は公開中の run だけを見る。
    """
    conn = _open_ro(market_db)
    try:
        _raise_if_priced(conn, market_db.name, published_only=published_only)
    except sqlite3.DatabaseError:
        raise ValueError(f"{market_db.name} が SQLite として開けない") from None
    finally:
        conn.close()


def _gunzip(data: bytes, label: str) -> bytes:
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
            raw = stream.read(MAX_DB_BYTES + 1)
    except (OSError, EOFError, zlib.error):
        raise ValueError(f"{label} が gzip として読めない") from None
    if len(raw) > MAX_DB_BYTES:
        raise ValueError(f"{label} を解いた後が {MAX_DB_BYTES} バイトを超える")
    return raw


def _check_raw_names(raw: bytes, label: str) -> None:
    found = _RAW_FORBIDDEN_RE.search(raw)
    if found:
        raise ValueError(f"{label} に株価・個人データの表の名前がある: {found.group(1).decode('ascii')}")


def check_db_bytes(
    raw: bytes, allowed: Mapping[str, list[str]], label: str, *, unpriced: bool
) -> None:
    """解いた SQLite のバイト列を、メモリの中で開いて検査する（ファイルに書かない）。"""
    _check_raw_names(raw, label)
    conn = sqlite3.connect(":memory:")
    try:
        try:
            conn.deserialize(raw)
        except (sqlite3.DatabaseError, ValueError, OverflowError):
            raise ValueError(f"{label} が SQLite として開けない") from None
        _check_connection(conn, allowed, label)
        if unpriced:
            try:
                _raise_if_priced(conn, label, published_only=False)
            except sqlite3.DatabaseError:
                raise ValueError(f"{label} が SQLite として開けない") from None
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 置き場①の木（data/）
# ---------------------------------------------------------------------------


def _is_link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def _load_manifest(path: Path) -> dict[str, object]:
    """`data/manifest.json` を読んで、形を検査する（中身の値の意味は見ない）。"""
    raw = path.read_bytes()
    if len(raw) > MAX_MANIFEST_BYTES:
        raise ValueError(f"{path.name} が大きすぎる")
    _check_raw_names(raw, path.name)
    try:
        body = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ValueError(f"{path.name} が JSON として読めない") from None
    if not isinstance(body, dict) or set(body) != _MANIFEST_KEYS:
        raise ValueError(f"{path.name} の欄が決めた形と違う")
    if body["format"] != MANIFEST_FORMAT or type(body["format"]) is not int:
        raise ValueError(f"{path.name} の format が違う")
    data_id = body["data_id"]
    if not isinstance(data_id, str) or not _DATA_ID_RE.fullmatch(data_id):
        raise ValueError(f"{path.name} の data_id が {DATA_ID_LENGTH} 桁の 16 進でない")
    files = body["files"]
    if not isinstance(files, dict) or set(files) != set(EXPECTED_FILES):
        raise ValueError(f"{path.name} の files が決めたファイルの一覧と違う")
    for name, entry in files.items():
        if (
            not isinstance(entry, dict)
            or set(entry) != {"sha256", "bytes"}
            or not isinstance(entry["sha256"], str)
            or not _SHA256_RE.fullmatch(entry["sha256"])
            or type(entry["bytes"]) is not int
            or entry["bytes"] < 0
        ):
            raise ValueError(f"{path.name} の files の {name} の欄が決めた形と違う")
    return body


def _check_data_folder(folder: Path, manifest: Mapping[str, object] | None) -> None:
    """`data/<data_id>/` の中身。`manifest` があれば（今の版）、sha256 と `data_id` も照らす。"""
    present: dict[str, Path] = {}
    for entry in sorted(folder.iterdir()):
        label = f"{folder.name}/{entry.name}"
        if _is_link(entry) or not entry.is_file():
            raise ValueError(f"{label} がファイルでない")
        match = _FACTS_FILE_RE.fullmatch(entry.name)
        if entry.name != CORE_FILE and not (match and int(match.group(1)) < FACTS_PARTS):
            raise ValueError(f"{label} は決めたファイル名（{CORE_FILE}・facts-NN.db.gz）でない")
        present[entry.name] = entry
    if manifest is not None:
        missing = [name for name in EXPECTED_FILES if name not in present]
        if missing:
            raise ValueError(f"{folder.name} に manifest にあるファイルが無い: {missing[:3]}")
    digests: dict[str, str] = {}
    sizes: dict[str, int] = {}
    for name, path in present.items():
        label = f"{folder.name}/{name}"
        body = path.read_bytes()
        raw = _gunzip(body, label)
        if name == CORE_FILE:
            check_db_bytes(raw, CORE_TABLES, label, unpriced=True)
        else:
            check_db_bytes(raw, FACTS_TABLES, label, unpriced=False)
        digests[name] = hashlib.sha256(body).hexdigest()
        sizes[name] = len(body)
    if manifest is None:
        return
    files = manifest["files"]
    assert isinstance(files, dict)
    for name in EXPECTED_FILES:
        entry = files[name]
        if digests[name] != entry["sha256"] or sizes[name] != entry["bytes"]:
            raise ValueError(f"{folder.name}/{name} の sha256 または大きさが manifest と違う")
    if compute_data_id(digests) != manifest["data_id"]:
        raise ValueError("manifest の data_id が、ファイルの sha256 の一覧から決めた値と違う")


def check_public_tree(root: Path, *, allow_previous: bool = False) -> None:
    """置き場①の木（`root/data/`）が、公開してよいものだけかを確かめる。外れたら ValueError。

    `data/` の下は `manifest.json` と `<data_id>/`（`core.db.gz`・`facts-00.db.gz`〜`facts-63.db.gz`）だけ。
    `allow_previous` のときは `<data_id>` のフォルダを 2 つまで（今の版と、前の日の版）。
    各ファイルを解き、SQLite として開けること・表と列が許可リストの中だけであること・株価・個人データの
    表の名前が無いこと・core に株価つきの行が無いことを確かめる。今の版は manifest の sha256・大きさ・
    `data_id` とも照らす（⚠ 内容の検査を先に行い、manifest との照合は最後）。
    `root/data/` が無ければ何も確かめない（公開データがまだ無い木）。
    """
    data = root / "data"
    if not os.path.lexists(data):
        return
    if _is_link(data) or not data.is_dir():
        raise ValueError("data がフォルダでない")
    folders: list[Path] = []
    manifest_path: Path | None = None
    for entry in sorted(data.iterdir()):
        if _is_link(entry):
            raise ValueError(f"data/{entry.name} がリンク")
        if entry.is_file() and entry.name == MANIFEST_FILE:
            manifest_path = entry
        elif entry.is_dir():
            if not _DATA_ID_RE.fullmatch(entry.name):
                raise ValueError(f"data の下に data_id の形でないフォルダ: {entry.name}")
            folders.append(entry)
        else:
            raise ValueError(f"data の下に決めたもの以外がある: {entry.name}")
    if manifest_path is None:
        raise ValueError(f"data/{MANIFEST_FILE} が無い")
    limit = 2 if allow_previous else 1
    if len(folders) > limit:
        raise ValueError(f"data_id のフォルダが {len(folders)} 個ある（{limit} 個まで）")
    manifest = _load_manifest(manifest_path)
    current = [folder for folder in folders if folder.name == manifest["data_id"]]
    if not current:
        raise ValueError("manifest の data_id のフォルダが無い")
    for folder in folders:
        _check_data_folder(folder, manifest if folder in current else None)


# ---------------------------------------------------------------------------
# アプリの一式（置く前の検査）
# ---------------------------------------------------------------------------


def _open_memory(raw: bytes, label: str) -> sqlite3.Connection:
    if not raw:  # 0 バイトは deserialize が MemoryError になる
        raise ValueError(f"{label} が SQLite として開けない")
    conn = sqlite3.connect(":memory:")
    try:
        conn.deserialize(raw)
    except (sqlite3.DatabaseError, ValueError, OverflowError, MemoryError):
        conn.close()
        raise ValueError(f"{label} が SQLite として開けない") from None
    return conn


def _looks_fake_market(conn: sqlite3.Connection) -> bool:
    """確認用の market が架空のデータだと確かめられるか（件数だけを見る。値は返さない）。

    - `cik` の列を持つ**すべての表**で、`cik` が全行 NOT NULL・整数・`FAKE_CIK_MIN` 以上
    - 許可リスト（`MARKET_TABLES`）で `cik` を持つ表が DB にあれば、その表は `cik` の列を持つ
      （列を外して架空の判定をすり抜けるのを止める）
    - `securities` が `FAKE_MAX_SECURITIES` 行以下（`securities` が無ければ確かめられない）
    本物の株価つきの DB は、本物の範囲の CIK を持つので、ここで外れる。
    """
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
    if "securities" not in tables:
        return False
    if conn.execute("SELECT count(*) FROM securities").fetchone()[0] > FAKE_MAX_SECURITIES:
        return False
    for table in tables:
        if "cik" not in [r[1] for r in conn.execute(f"PRAGMA table_xinfo({_q(table)})")]:
            if "cik" in MARKET_TABLES.get(table, ()):
                return False
            continue
        bad = conn.execute(
            f"SELECT count(*) FROM {_q(table)}"
            " WHERE cik IS NULL OR typeof(cik) != 'integer' OR cik < ?",
            (FAKE_CIK_MIN,),
        ).fetchone()[0]
        if bad:
            return False
    return True


# b-tree の葉のページの種類（表・索引）と、表の内側のページ。ページの先頭の 1 バイト
_LEAF_PAGE_KINDS = (0x0D, 0x0A)
_TABLE_INTERIOR = 0x05


def _schema_pages(raw: bytes, page_size: int, label: str) -> set[int]:
    """表の定義（`sqlite_master`。1 ページ目が根）の木に属するページの番号。表が多いと葉が分かれる。"""
    total = len(raw) // page_size
    pages: set[int] = set()
    pending = [1]
    while pending:
        number = pending.pop()
        # 同じページに 2 度来る（輪になっている）・範囲の外を指す、は壊れたファイルとして止める
        if number in pages or not 1 <= number <= total:
            raise ValueError(f"{label} の表の定義のページをたどれない")
        pages.add(number)
        base = (number - 1) * page_size
        head = base + (100 if number == 1 else 0)
        if raw[head] != _TABLE_INTERIOR:
            continue
        cells = int.from_bytes(raw[head + 3 : head + 5], "big")
        if head + 12 + 2 * cells > base + page_size:
            raise ValueError(f"{label} の表の定義のページをたどれない")
        pending.append(int.from_bytes(raw[head + 8 : head + 12], "big"))  # いちばん右の子
        for index in range(cells):
            pointer = int.from_bytes(raw[head + 12 + 2 * index : head + 14 + 2 * index], "big")
            if not 0 < pointer <= page_size - 4:
                raise ValueError(f"{label} の表の定義のページをたどれない")
            pending.append(int.from_bytes(raw[base + pointer : base + pointer + 4], "big"))
    return pages


def _require_no_leftovers(raw: bytes, label: str, *, empty_pages: bool) -> None:
    """消した行の中身がファイルに残っていないか。外れたら ValueError。

    - 空きページ（`PRAGMA freelist_count`）が 0。消した表や、大量に消した行のページはここに残る。
      確認用の 2 つの DB は `tools/build_web/fake_data.py` の `build_check_*` が `VACUUM INTO` で詰め直して作るので 0。
    - `empty_pages` が真（中身が空の表だけの personal）なら、表の定義（`sqlite_master`）の木の外のどのページも
      b-tree の葉で、解放した領域（freeblock・断片）が無く、セルの外の使っていない所がすべて 0。行を消すと、中身は
      そこに残る。新しく作ったページは 0 で埋まっているので、SQLite の版によらない。表の定義の木は、定義を書き直した
      ときの解放した領域を持ちうるが、行のデータは入らないので見ない。
    「詰め直しても同じバイト列か」で確かめる形は、SQLite の版でバイト列が変わり、Actions（3.45 系）で正しい DB を
    止めたのでやめた（2026-12-13 の deploy-app）。
    """
    conn = _open_memory(raw, label)
    try:
        free = conn.execute("PRAGMA freelist_count").fetchone()[0]
    except sqlite3.DatabaseError:
        raise ValueError(f"{label} が SQLite として開けない") from None
    finally:
        conn.close()
    if free:
        raise ValueError(f"{label} に空きページがある（{free} ページ。消した中身が残りうる。詰め直して作る）")
    if not empty_pages:
        return
    page_size = int.from_bytes(raw[16:18], "big")
    page_size = 65536 if page_size == 1 else page_size
    if page_size < 512 or len(raw) % page_size:
        raise ValueError(f"{label} のページの大きさが読めない")
    schema = _schema_pages(raw, page_size, label)
    for number in range(2, len(raw) // page_size + 1):
        if number in schema:
            continue
        page = raw[(number - 1) * page_size : number * page_size]
        cells = int.from_bytes(page[3:5], "big")
        content_start = int.from_bytes(page[5:7], "big") or 65536
        if page[0] not in _LEAF_PAGE_KINDS or page[1:3] != b"\x00\x00" or page[7]:
            raise ValueError(f"{label} のページ {number} に、空の表のページでない形か、解放した領域がある")
        if any(page[8 + 2 * cells : content_start]):
            raise ValueError(f"{label} のページ {number} の使っていない所に、消した中身が残っている")


def check_check_market_bytes(raw: bytes, label: str) -> None:
    """確認用の market（`b/<id>/data/check-market.db`）の検査。外れたら ValueError。

    表と列は market の許可リスト（`MARKET_TABLES`。`daily.yml` の控えの検査と同じ）の中だけ。
    株価つきの検査（`assert_unpriced` と同じ）は、中身が架空と確かめられたとき（`_looks_fake_market`）だけ外す。
    この DB は、起動の確認用に架空の株価つきの採点を持つ。
    """
    _check_raw_names(raw, label)
    conn = _open_memory(raw, label)
    try:
        try:
            _check_connection(conn, MARKET_TABLES, label)
            if not _looks_fake_market(conn):
                _raise_if_priced(conn, label, published_only=False)
        except sqlite3.DatabaseError:
            raise ValueError(f"{label} が SQLite として開けない") from None
    finally:
        conn.close()
    _require_no_leftovers(raw, label, empty_pages=False)  # 中身の検査の後（外れたときの文言は中身の問題を先に出す）


def check_check_personal_bytes(raw: bytes, label: str) -> None:
    """確認用の personal（`b/<id>/data/check-personal.db`）の検査。外れたら ValueError。

    空の personal だけを通す: 表の名前は `PERSONAL_TABLES` の中だけ・ビューとトリガーは無し・
    すべての表が 0 行。版の表（`alembic_version_personal`）だけは、列が `version_num` だけで、
    `p` と数字 4 桁の版番号を最大 1 行持つ。
    ⚠ personal の表の名前は `FORBIDDEN_TABLES` にあるので、ほかの検査（`_check_connection`）は通せない。
    行が 0 でも、消した行の中身がファイルに残りうるので、残りが無いかも確かめる（`_require_no_leftovers`。中身の検査の後）。
    """
    conn = _open_memory(raw, label)
    try:
        try:
            objects = conn.execute(
                "SELECT type, name, tbl_name FROM sqlite_master WHERE name NOT LIKE 'sqlite\\_%' ESCAPE '\\'"
            ).fetchall()
            tables = [name for kind, name, _ in objects if kind == "table"]
            extra = [t for t in tables if t not in PERSONAL_TABLES]
            if extra:
                raise ValueError(f"{label} に personal の版の表に無い表: {extra}")
            other = [
                name
                for kind, name, tbl in objects
                if kind != "table" and (kind != "index" or tbl not in PERSONAL_TABLES)
            ]
            if other:
                raise ValueError(f"{label} に許可リストに無いもの（ビュー・トリガーなど）: {other}")
            for table in tables:
                count = conn.execute(f"SELECT count(*) FROM {_q(table)}").fetchone()[0]
                if table != _PERSONAL_VERSION_TABLE:
                    if count:
                        raise ValueError(f"{label} の {table} に行がある（{count} 行。空のはず）")
                    continue
                columns = [r[1] for r in conn.execute(f"PRAGMA table_xinfo({_q(table)})")]
                if columns != ["version_num"]:
                    raise ValueError(f"{label} の {table} の列が version_num だけでない")
                versions = [r[0] for r in conn.execute(f"SELECT version_num FROM {_q(table)}")]
                if len(versions) > 1 or any(
                    not isinstance(v, str) or not _PERSONAL_VERSION_RE.fullmatch(v) for v in versions
                ):
                    raise ValueError(f"{label} の {table} が版番号（p と数字 4 桁）の最大 1 行でない")
        except sqlite3.DatabaseError:
            raise ValueError(f"{label} が SQLite として開けない") from None
    finally:
        conn.close()
    _require_no_leftovers(raw, label, empty_pages=True)


def _leading_bytes(path: Path, count: int) -> bytes:
    with path.open("rb") as stream:
        return stream.read(count)


def _gz_leading(path: Path, count: int) -> bytes:
    try:
        with gzip.open(path, "rb") as stream:
            return stream.read(count)
    except (OSError, EOFError, zlib.error):
        return b""


def _check_dot_name(name: str, shown: str, *, top_level: bool, allow: frozenset[str]) -> None:
    """`.` で始まる名前は止める。ルート直下で、`allow` に名指しされたものだけ通す。"""
    if name.startswith(".") and not (top_level and name in allow):
        raise ValueError(f"名前が . で始まるものがある: {shown}")


def check_site_tree(root: Path, *, allow_dot_names: frozenset[str] = frozenset()) -> None:
    """アプリの一式（配る木）を置く前の検査。外れたら ValueError。

    `.enc`（暗号文）・`docs/`・`data/private`・リンク、と、中身が SQLite（gzip の中も）なら表と列が
    公開データの許可リスト（`PUBLIC_TABLES`）の中だけであること。ファイル名では判定しない
    （名前を変えても中身で止める）。`.git` は見ない。zip の中までは見ない。
    例外は、パスが `b/<16 桁の 16 進>/data/check-market.db`・`check-personal.db` に完全に一致する確認用の
    2 つだけ（`check_check_market_bytes`・`check_check_personal_bytes` の専用の条件で照らす）。

    名前の検査（chaos 12）: `.` で始まる名前（`.env`・`.gitignore`・入れ子の `.git` を含む）・`CLAUDE.md`・
    `private` のフォルダは、どの深さでも止める。ルート直下の `.git` だけは見ない（gh-pages の作業木）。
    `.` で始まる名前を通したいときは、ルート直下の名前を `allow_dot_names` に名指しで渡す
    （配置用リポジトリの写しの `.github`。今の `tools/build_web` の出力と gh-pages の木に、通す名前は無い）。
    """
    if not root.is_dir():
        raise ValueError(f"{root.name} がフォルダでない")
    def unreadable(error: OSError) -> None:
        # `os.walk` は既定ではフォルダを読めなくても黙って飛ばす。検査できないものは通さない
        # （メッセージにはルートからの相対パスだけを出す）
        failed = Path(error.filename) if error.filename else root
        try:
            shown = failed.relative_to(root).as_posix()
        except ValueError:
            shown = failed.name
        raise ValueError(f"フォルダを読めず検査できない: {shown}") from None

    for dirpath, dirnames, filenames in os.walk(root, onerror=unreadable):
        here = Path(dirpath)
        if here == root and ".git" in dirnames:
            dirnames.remove(".git")
        relative = here.relative_to(root)
        for name in dirnames:
            path = here / name
            shown = (relative / name).as_posix()
            if _is_link(path):
                raise ValueError(f"リンクがある: {shown}")
            if name.lower() == "docs":
                raise ValueError(f"docs/ がある: {shown}")
            if name.lower() == "private" and relative.name.lower() == "data":
                raise ValueError(f"data/private がある: {shown}")
            if name.lower() == "private":
                raise ValueError(f"private/ がある: {shown}")
            _check_dot_name(name, shown, top_level=here == root, allow=allow_dot_names)
        for name in filenames:
            path = here / name
            shown = (relative / name).as_posix()
            if _is_link(path):
                raise ValueError(f"リンクがある: {shown}")
            _check_dot_name(name, shown, top_level=here == root, allow=allow_dot_names)
            if name.lower() == "claude.md":
                raise ValueError(f"CLAUDE.md がある: {shown}")
            if name.lower() == "private" and relative.name.lower() == "data":
                raise ValueError(f"data/private がある（ファイル）: {shown}")
            if path.suffix.lower() == ".enc":
                raise ValueError(f".enc のファイルがある: {shown}")
            head = _leading_bytes(path, 16)
            if head == _SQLITE_MAGIC:
                body = path.read_bytes()
                if _CHECK_MARKET_RE.fullmatch(shown):
                    check_check_market_bytes(body, shown)
                elif _CHECK_PERSONAL_RE.fullmatch(shown):
                    check_check_personal_bytes(body, shown)
                else:
                    check_db_bytes(body, PUBLIC_TABLES, shown, unpriced=False)
            elif head.startswith(_GZIP_MAGIC) and _gz_leading(path, 16) == _SQLITE_MAGIC:
                raw = _gunzip(path.read_bytes(), shown)
                check_db_bytes(raw, PUBLIC_TABLES, shown, unpriced=False)
