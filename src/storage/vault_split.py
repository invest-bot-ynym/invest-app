"""個人データの DB を、今の月の分（main）と古い月の分（月ごとのチャンク）に分ける。

置き場②（`vault/main.enc` と `vault/archive/<表>/<YYYY-MM>.enc`）に置く前の、平文の段階の処理。
暗号化と保存は `vault_v2.py` と置き場の側が行い、ここは SQLite のバイト列と JSON だけを扱う
（標準ライブラリの `sqlite3` だけ。Pyodide でも動く）。

- 分ける表は `ARCHIVE_TABLES`（増えるのは主に AI の回答と、日ごとの判定の行）。今の月より前の行だけをチャンクにし、
  今月の行と、分けない表はすべて main に残す。
- チャンクの平文は、表の行を主キーの順に並べた正規の JSON
  （`ensure_ascii=False`・`sort_keys=True`・区切り `(",", ":")`）の UTF-8。
  同じ行からは毎回同じバイト列ができるので、変わっていない月は暗号文を使い回せる。
- 行の月は、分ける列の値の先頭 7 文字（`YYYY-MM`）で決める。SQLite に入っている値は
  日時が `2026-12-01 09:00:00`（SQLAlchemy は `2026-12-01 09:00:00.000000`）、日付が `2026-12-01` で、
  どちらも先頭が `YYYY-MM`。
- 値の型は SQLite の型のまま JSON に写す（NULL・整数・実数・文字列）。BLOB は対象の表に
  使われていないので扱わず、見つけたら `ValueError`（黙って壊さない）。NaN・無限大も同じ。
"""

import json
import math
import re
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date

from src.storage.vault_v2 import VaultFormatError

ARCHIVE_TABLES: Mapping[str, str] = {
    "analysis_prompts": "created_at",
    "analysis_answers": "pasted_at",
    "rotation_snapshots": "evaluation_date",
    "daily_evaluations": "trade_date",
}
# 版の途中で増えた表。前の版の DB（移行の前の置き場・戻す控え）には無いので、無ければ分けずに進む
_ADDED_LATER = frozenset({"daily_evaluations"})

_MONTH_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])")
_PATH_RE = re.compile(r"^vault/archive/([a-z_]+)/(\d{4}-(?:0[1-9]|1[0-2]))\.enc$")

# SQLite の INTEGER の範囲（符号つき 64 ビット）
_INT_MIN = -(2**63)
_INT_MAX = 2**63 - 1

# JSON に写せる SQLite の値
_Value = None | int | float | str


@dataclass(frozen=True)
class SplitResult:
    """`split_personal` の結果。`chunks` のキーは `chunk_path` のパス。"""

    main_db: bytes
    chunks: dict[str, bytes]


def chunk_path(table: str, month: str) -> str:
    """チャンクのパス（`vault/archive/<表>/<YYYY-MM>.enc`）。"""
    return f"vault/archive/{table}/{month}.enc"


def is_chunk_path(path: str) -> bool:
    """`chunk_path` が作る形（分ける表・月は 01〜12）か。`join_personal` が受けるパスと同じ判定。"""
    matched = _PATH_RE.fullmatch(path)
    return matched is not None and matched.group(1) in ARCHIVE_TABLES


def _month_of(value: object) -> str | None:
    """列の値から `YYYY-MM` を取り出す。文字列でなければ、または形が違えば None。"""
    if isinstance(value, str) and _MONTH_RE.match(value):
        return value[:7]
    return None


def _open(db_bytes: bytes, error: type[Exception]) -> sqlite3.Connection:
    """バイト列の DB をメモリに開く。自動コミットにして、PRAGMA と VACUUM を明示の順で流せるようにする。

    SQLite でない・壊れた・WAL の印付き・空のバイト列は、`deserialize` か最初の読み取りで例外になるので、
    呼び出し側の流儀の例外 `error`（`join_personal` は `VaultFormatError`、`split_personal` は `ValueError`）に包む。
    """
    conn = sqlite3.connect(":memory:", isolation_level=None)
    try:
        conn.deserialize(db_bytes)
        conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
    except (MemoryError, sqlite3.Error) as cause:  # 空のバイト列は MemoryError
        conn.close()
        raise error("SQLite として開けません") from cause
    return conn


def _columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')]


def _primary_key(conn: sqlite3.Connection, table: str) -> list[str]:
    """主キーの列を、主キーの中の順に並べて返す。"""
    pk = [(row[5], row[1]) for row in conn.execute(f'PRAGMA table_info("{table}")') if row[5] > 0]
    return [name for _, name in sorted(pk)]


def _canonical(table: str, columns: Sequence[str], rows: Sequence[Sequence[_Value]]) -> bytes:
    payload = {"table": table, "columns": list(columns), "rows": [list(row) for row in rows]}
    try:
        text = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        return text.encode("utf-8")
    except ValueError as error:
        raise ValueError(f"表 {table} の値を JSON にできません（NaN・無限大）") from error


def split_personal(db_bytes: bytes, *, today: date) -> SplitResult:
    """`today` の月より前の行を、表と月ごとのチャンクに分ける。残りが main。"""
    current_month = f"{today.year:04d}-{today.month:02d}"
    conn = _open(db_bytes, ValueError)
    try:
        chunks: dict[str, bytes] = {}
        old_tables: list[tuple[str, str]] = []
        for table, column in ARCHIVE_TABLES.items():
            columns = _columns(conn, table)
            if not columns and table in _ADDED_LATER:
                continue
            if column not in columns:
                raise ValueError(f"表 {table} が個人データの DB にありません")
            order = ",".join(f'"{name}"' for name in _primary_key(conn, table))
            by_month: dict[str, list[tuple[_Value, ...]]] = {}
            for row in conn.execute(f'SELECT * FROM "{table}" ORDER BY {order}'):
                for value in row:
                    if isinstance(value, bytes):
                        raise ValueError(f"表 {table} に BLOB の値があります（チャンクの JSON にできません）")
                month = _month_of(row[columns.index(column)])
                if month is None:
                    raise ValueError(f"表 {table} の列 {column} の値から月を読めません")
                if month < current_month:
                    by_month.setdefault(month, []).append(row)
            for month, rows in by_month.items():
                chunks[chunk_path(table, month)] = _canonical(table, columns, rows)
            if by_month:
                old_tables.append((table, column))
        # 外部キーを切ってから消す。入れたままだと、先月のプロンプトの削除で今月の回答まで CASCADE で消える
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("BEGIN")
        for table, column in old_tables:
            conn.execute(f'DELETE FROM "{table}" WHERE substr("{column}", 1, 7) < ?', (current_month,))
        conn.execute("COMMIT")
        conn.execute("VACUUM")
        return SplitResult(main_db=conn.serialize(), chunks=chunks)
    finally:
        conn.close()


def _parse_chunk(path: str, data: bytes, main_columns: Mapping[str, list[str]]) -> tuple[str, list[str], list[list[_Value]]]:
    """チャンク 1 つを読んで、パスと中身が合っているか確かめる。合わなければ `VaultFormatError`。"""
    matched = _PATH_RE.fullmatch(path)
    if matched is None:
        raise VaultFormatError(f"チャンクのパスの形が違います: {path}")
    path_table, path_month = matched.group(1), matched.group(2)
    if path_table not in ARCHIVE_TABLES:
        raise VaultFormatError(f"分ける表ではありません: {path_table}")

    def reject_constant(name: str) -> None:
        raise ValueError(name)

    try:
        payload = json.loads(data.decode("utf-8"), parse_constant=reject_constant)
    except (ValueError, RecursionError) as error:  # UnicodeDecodeError・JSONDecodeError を含む。深い入れ子は RecursionError
        raise VaultFormatError(f"チャンクを読めません: {path}") from error
    if not isinstance(payload, dict) or set(payload) != {"table", "columns", "rows"}:
        raise VaultFormatError(f"チャンクの形が違います: {path}")
    table, columns, rows = payload["table"], payload["columns"], payload["rows"]
    if table != path_table:
        raise VaultFormatError(f"チャンクの表がパスと違います: {path}")
    if columns != main_columns[path_table]:
        raise VaultFormatError(f"チャンクの列が DB の表と違います: {path}")
    if not isinstance(rows, list):
        raise VaultFormatError(f"チャンクの行の形が違います: {path}")
    month_index = columns.index(ARCHIVE_TABLES[path_table])
    for row in rows:
        if not isinstance(row, list) or len(row) != len(columns):
            raise VaultFormatError(f"チャンクの行の長さが列と違います: {path}")
        for value in row:
            if value is not None and (isinstance(value, bool) or not isinstance(value, int | float | str)):
                raise VaultFormatError(f"チャンクの値の型が違います: {path}")
            if isinstance(value, int) and not _INT_MIN <= value <= _INT_MAX:
                raise VaultFormatError(f"チャンクの整数が SQLite の範囲の外です: {path}")
            if isinstance(value, float) and not math.isfinite(value):  # 1e999 は inf になる
                raise VaultFormatError(f"チャンクの実数が有限ではありません: {path}")
        if _month_of(row[month_index]) != path_month:
            raise VaultFormatError(f"チャンクの行の月がパスと違います: {path}")
    return path_table, columns, rows


def join_personal(main_db: bytes, chunks: Mapping[str, bytes]) -> bytes:
    """main にチャンクの行を戻した DB を返す。チャンクの中身が合わない・戻した後に外部キーが切れていれば `VaultFormatError`。"""
    conn = _open(main_db, VaultFormatError)
    try:
        main_columns = {table: _columns(conn, table) for table in ARCHIVE_TABLES}
        parsed = [_parse_chunk(path, chunks[path], main_columns) for path in sorted(chunks)]
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("BEGIN")
        try:
            for table, columns, rows in parsed:
                names = ",".join(f'"{name}"' for name in columns)
                marks = ",".join("?" for _ in columns)
                conn.executemany(f'INSERT INTO "{table}" ({names}) VALUES ({marks})', rows)
            violations = conn.execute("PRAGMA foreign_key_check").fetchall()
            if violations:
                raise VaultFormatError("戻した行の外部キーが切れています（必要なチャンクが足りません）")
            conn.execute("COMMIT")
        except VaultFormatError:
            conn.execute("ROLLBACK")
            raise
        except (sqlite3.Error, ValueError) as error:
            # 主キー・一意制約・CHECK の違反（sqlite3.Error）と、文字列の値が UTF-8 にできない
            # 孤立サロゲートを含むとき（UnicodeEncodeError は ValueError の仲間）
            raise VaultFormatError("チャンクの行を DB に戻せません") from error
        conn.execute("VACUUM")
        return conn.serialize()
    finally:
        conn.close()
