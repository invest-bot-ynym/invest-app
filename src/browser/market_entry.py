"""Worker（Pyodide）から呼ぶ、公開データ（core・facts）と上書きの入口（P3 Task 8。判断 16・17・20・24。不変条件 M5・M6）。

置き場①の公開データ（`core.db.gz` と、CIK で分けた `facts-NN.db.gz`）と、置き場③の上書き（候補の一式）を、
検査してから `market.db` に取り込む。Worker は `place_core`（起動のとき）→ `facts_needed` → `load_facts_part`
（銘柄の詳細の前）→ `pick_overlay` → `apply_overlay`（契機のたび）の順に呼び、画面の知らせの材料を `data_status` で
受け取る。引数と戻り値は bytes・str・JSON の文字列だけ（`worker_entry` と同じ）。状態（今の `data_id`・読み込んだ
facts の分割・取得の状態・合図の説明の数字）はこのモジュールの中に持つ。
合図の説明の数字（置き場③の `guides.json`）は `set_guides`、答え合わせの集計（`followup-summary.json`）は
`set_followup` で受け、端末には保存しない。

- `check_core`: 置く前の検査だけ（何も書かない）。`place_core` が先頭で通す。
- 公開データは「許可リスト」の表と列だけ。許可リストの写しをここに持つ（配るアプリは `tools/` を持たない）。
  作る側（`tools/build_data/allowlist.py`）と同じ値であることは `tests/test_market_entry.py` が確かめる。
- core は版の表（`alembic_version`）と facts の表（`FACTS_TABLES`）を持たない。`place_core` は、置く `market.db` に
  版の表（manifest の `schema_head`）と facts の表（モデルの定義のまま・空）を足す。
  これが無いとアプリの版の照合が「未適用」になり、facts を足す先も無い。

⚠ 失敗の文言に、URL・応答の本文・キー・トークン・行の値を入れない（M6）。例外は決まった種類（`PublicDataError`・
`OverlayError`）に直し、内部の例外を連鎖に残さない（`apply_overlay`）。
"""

import gzip
import hashlib
import io
import json
import os
import re
import sqlite3
import zlib
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from src.analysis.candidates import CANDIDATES_VERSION
from src.analysis.followup import Summary
from src.analysis.market_figures import MarketFigures
from src.market import candidate_overlay
from src.market.candidate_followup import parse_summary
from src.market.candidate_overlay import OverlayError, OverlayFormatError
from src.market.guide_numbers import Guides, parse_guides
from src.market.public_data import FACTS_PARTS, facts_file_name, facts_part
from src.market.us_market_calendar import expected_bar_date, trading_days
from src.market.us_market_time import new_york_offset_hours
from src.storage import candidates_repo
from src.storage.config import database_url
from src.storage.schema_heads import expected_from_env

# 解いた後の大きさの上限（圧縮爆弾を避ける。core は約 1.5 MB・facts の 1 分割は約 1 MB の gzip）
MAX_DB_BYTES = 64 * 1024 * 1024
MAX_MANIFEST_BYTES = 4 * 1024 * 1024
# 読める manifest の形の番号（作る側は `tools/build_data/allowlist.py` の `MANIFEST_FORMAT`）
MANIFEST_FORMAT = 2

# 公開データの許可リスト（表 → 列）。`tools/build_data/allowlist.py` の `CORE_TABLES`・`FACTS_TABLES` の写し
CORE_TABLES: dict[str, list[str]] = {
    "securities": [
        "id", "symbol", "cik", "name", "exchange", "is_etf", "is_test_issue",
        "financial_status", "eligibility", "reason", "updated_at",
    ],
    "sec_company_info": ["cik", "sic", "updated_at"],
    # 会社ごとの材料（`input_signature`・`computed_at` は公開しない）
    "company_materials": [
        "cik", "definition_version", "basis_accn", "basis_form", "basis_period_end", "basis_accepted",
        "revenue_growth", "gross_profit_growth", "gross_profit_to_assets", "gross_margin",
        "share_change", "asset_profit_gap", "payout_ratio", "fcf_coverage", "dps_ttm", "dps_latest",
        "dividend_change",
        "dividend_streak_years", "is_loss", "operating_cf_falling", "debt_rising", "dividend_cut",
        "dividend_cut_reason", "filings_8k_from", "next_report_estimate", "next_report_source",
        "last_report_filed", "revenue_growth_prior",
    ],
    # 10-K・10-Q の本体の名前（書類の URL を作る。作り直し③ B 部）
    "sec_report_documents": ["cik", "form", "accn", "filed", "period_end", "document"],
    # 候補の一式を当てる先（端末だけが書く。公開データでは空）
    "candidate_sets": [
        "id", "trade_date", "fetched_at", "rules_version", "materials_version", "base_data_id",
    ],
    "candidate_rows": ["id", "set_id", "symbol", "cik", "segment", "state", "rank_value", "checks"],
}  # fmt: skip
# core の表のうち、置くときにモデルの定義で作り直すもの（core の表は主キーも制約も持たず、端末が行を足せないため）
_DEVICE_TABLES = ("candidate_sets", "candidate_rows")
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
    # 8-K の一覧（詳細を開いたときに読む。作り直し② B 部 判断 3）
    "sec_8k_filings": ["id", "cik", "accn", "filed", "form", "items"],
}  # fmt: skip

# 判断 20: 足が確定する現地 16:30（`us_market_time` の `_SESSION_CLOSE` と同じ）から、この時間たって
# 使っている上書きが T より古ければ知らせる。公開データの `sec_through` は、T から取引日でこの日数以上古ければ知らせる
_SESSION_CLOSE = time(16, 30)
_STALE_PRICES_AFTER = timedelta(hours=6)
_STALE_SEC_TRADING_DAYS = 3

# manifest の日付（`built_at`・`sec_through`）の範囲。公開データは 2000 年より前には無く、2100 年より先も想定しない
_MIN_DAY = date(2000, 1, 1)
_MAX_DAY = date(2100, 1, 1)

_DATA_ID_RE = re.compile(r"[0-9a-f]{16}")
# 銘柄の詳細（`/holdings/{ticker}`）とプロンプト（`…/prompt`）・資料を読む（`…/filings`）・仮説を作る（`…/thesis`・
# `…/thesis/prompt`）・比べ（`…/compare/{other}` と `…/compare/{other}/prompt`。2 銘柄ぶん要る）。
# 財務の推移とプロンプトの材料と 8-K の一覧が facts を使う
_DETAIL_RE = re.compile(
    r"/holdings/([^/]+)(?:/prompt|/filings|/thesis(?:/prompt)?|/compare/([^/]+)(?:/prompt)?)?/?"
)

_CORE_STATES = frozenset({"fresh", "fallback"})
_OVERLAY_SOURCES = frozenset({"fresh", "device", "none"})
_OVERLAY_ERRORS = frozenset({"", "auth", "unreachable", "waiting", "format"})
# Worker はこの文言で形式の違いを見分ける（`web/worker/50-market.js` の `OVERLAY_FORMAT_ERROR`）
_FORMAT_MESSAGE = "上書きの形式が、この一式の読める形式と違う"
_APPLY_FAILED = "上書きを当てられませんでした"
_CLEAR_FAILED = "上書きを外せませんでした"
_NO_CORE = "公開データがまだ置かれていません"


class PublicDataError(ValueError):
    """公開データ（core・facts・manifest）が、決めた形・範囲・版に合わない。文言は固定で、値を含めない。"""


class PublicDataVersionError(PublicDataError):
    """core の版（manifest の `schema_head`・`format`）が、一式の期待する版と違う（期待が空のときを含む）。"""


# Worker はこの文言で版の違いを見分けて、案内を替える（`web/worker/50-market.js` の `CORE_VERSION_ERROR`）
_VERSION_MESSAGE = "manifest の schema_head が、一式の schema_heads.json と合わない"


@dataclass
class _State:
    data_id: str = ""
    manifest: dict[str, Any] = field(default_factory=dict)
    loaded_parts: set[int] = field(default_factory=set)  # 1 社でも facts を足した分割
    whole_parts: set[int] = field(default_factory=set)  # 全部の会社を足した分割
    loaded_ciks: set[int] = field(default_factory=set)  # facts を足した会社
    overlay_trade_date: date | None = None
    overlay_rules: str = ""  # 使っている候補の一式の、候補の決まりの版
    market: MarketFigures | None = None  # 使っている候補の一式の、市場の数字
    # 使っている候補の一式の、値段の高さ（（銘柄, CIK）→ 割合）。前の形式の一式では None
    valuation: dict[tuple[str, int], int] | None = None
    core_state: str = "fresh"
    overlay_source: str = "none"
    overlay_error: str = ""


_state = _State()
# 合図の説明の数字と、答え合わせの集計。core を置き直しても残すので `_State` の外に持つ
_guides: Guides | None = None
_followup: Summary | None = None


def reset() -> None:
    """このモジュールの状態を、何も置いていない状態に戻す（試験と、Worker の起動し直しの前）。"""
    global _state, _guides, _followup
    _state = _State()
    _guides = None
    _followup = None


def current_data_id() -> str:
    """今の core の `data_id`。まだ置いていなければ空文字。"""
    return _state.data_id


# ---- 部品 ----


def _worker_entry() -> Any:
    """`worker_entry`（共有エンジンの扱い）。循環を避けるため、使うときに読み込む。"""
    from src.browser import worker_entry

    return worker_entry


def _market_path() -> Path:
    database = make_url(database_url()).database
    if not database:
        raise PublicDataError("市場データの場所が決まっていません")
    return Path(database)


def _as_bytes(data: object, what: str) -> bytes:
    """バイト列（ブラウザの `to_py()` は memoryview を返す）を `bytes` にする。それ以外は `PublicDataError`。"""
    if not isinstance(data, bytes | bytearray | memoryview):
        raise PublicDataError(f"{what}がバイト列でない")
    return bytes(data)


def _gunzip(data: object, what: str) -> bytes:
    body = _as_bytes(data, what)
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(body)) as stream:
            raw = stream.read(MAX_DB_BYTES + 1)
    except (OSError, EOFError, zlib.error):
        raise PublicDataError(f"{what}が gzip として読めない") from None
    if len(raw) > MAX_DB_BYTES:
        raise PublicDataError(f"{what}を解いた後が {MAX_DB_BYTES} バイトを超える")
    return raw


def _open_memory(raw: bytes, what: str) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    try:
        conn.deserialize(raw)
    except (sqlite3.Error, ValueError, OverflowError, MemoryError):
        conn.close()
        raise PublicDataError(f"{what}が SQLite として開けない") from None
    return conn


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _shown(names: list[str]) -> str:
    """文言に出す名前（3 つまで・40 字まで）。"""
    return ", ".join(repr(name[:40]) for name in names[:3])


def _check_tables(conn: sqlite3.Connection, allowed: dict[str, list[str]], what: str) -> None:
    """表と列が許可リストと同じ（余分も不足も無い）ことを確かめる。ビュー・トリガーは許さない。"""
    try:
        objects = conn.execute(
            "SELECT type, name, tbl_name FROM sqlite_master WHERE name NOT LIKE 'sqlite\\_%' ESCAPE '\\'"
        ).fetchall()
        tables = [name for kind, name, _ in objects if kind == "table"]
        extra = [name for name in tables if name not in allowed]
        if extra:
            raise PublicDataError(f"{what}に許可リストに無い表がある: {_shown(extra)}")
        # 表の上の索引は許す。ビュー・トリガーは、別の表の中身を読めるので許さない
        others = [name for kind, name, tbl in objects if kind != "table" and (kind != "index" or tbl not in allowed)]
        if others:
            raise PublicDataError(f"{what}に許可リストに無いもの（ビュー・トリガーなど）がある: {_shown(others)}")
        missing = [name for name in allowed if name not in tables]
        if missing:
            raise PublicDataError(f"{what}に許可リストの表が無い: {_shown(missing)}")
        for table, columns in allowed.items():
            # table_info は生成列・隠し列を返さない。table_xinfo で全部の列を見る
            found = [row[1] for row in conn.execute(f"PRAGMA table_xinfo({_quoted(table)})")]
            if set(found) != set(columns):
                raise PublicDataError(f"{what}の {table} の列が許可リストと違う")
    except sqlite3.DatabaseError:
        raise PublicDataError(f"{what}が SQLite として開けない") from None


def _parse_manifest(manifest_json: object) -> dict[str, Any]:
    """`data/manifest.json` を読んで、ここで使う欄の形を確かめる（値の意味は呼ぶ側が照らす）。"""
    if isinstance(manifest_json, bytes | bytearray | memoryview):
        manifest_json = bytes(manifest_json).decode("utf-8", errors="replace")
    if not isinstance(manifest_json, str):
        raise PublicDataError("manifest が文字列でない")
    if len(manifest_json) > MAX_MANIFEST_BYTES:
        raise PublicDataError("manifest が大きすぎる")
    try:
        body = json.loads(manifest_json)
    except (ValueError, RecursionError):
        raise PublicDataError("manifest が JSON として読めない") from None
    if not isinstance(body, dict):
        raise PublicDataError("manifest が辞書でない")
    data_id = body.get("data_id")
    if not isinstance(data_id, str) or not _DATA_ID_RE.fullmatch(data_id):
        raise PublicDataError("manifest の data_id が 16 桁の 16 進でない")
    schema_head = body.get("schema_head")
    if not isinstance(schema_head, str) or not schema_head:
        raise PublicDataError("manifest の schema_head が文字列でない")
    if type(body.get("format")) is not int:
        raise PublicDataError("manifest の format が整数でない")
    built_at = body.get("built_at")
    if not isinstance(built_at, str):
        raise PublicDataError("manifest の built_at が文字列でない")
    try:
        built_day = datetime.fromisoformat(built_at).date()
    except ValueError:
        raise PublicDataError("manifest の built_at が日時でない") from None
    if not _MIN_DAY <= built_day < _MAX_DAY:
        raise PublicDataError("manifest の built_at が範囲外")
    sec_through = body.get("sec_through")
    if sec_through is not None:
        if not isinstance(sec_through, str):
            raise PublicDataError("manifest の sec_through が文字列でない")
        try:
            sec_day = date.fromisoformat(sec_through)
        except ValueError:
            raise PublicDataError("manifest の sec_through が日付でない") from None
        # 作った日（UTC と現地の日付の差を 1 日見る）より先の日付は無い。ありえない日付は後の計算を壊す
        if not _MIN_DAY <= sec_day <= built_day + timedelta(days=1):
            raise PublicDataError("manifest の sec_through が範囲外")
    if not isinstance(body.get("quarantined"), list):
        raise PublicDataError("manifest の quarantined が配列でない")
    if not isinstance(body.get("files"), dict):
        raise PublicDataError("manifest の files が辞書でない")
    return body


def _require_materials(conn: sqlite3.Connection) -> None:
    """core が空でないこと（銘柄と会社の材料が 1 行以上ある）。"""
    try:
        found = conn.execute(
            "SELECT EXISTS (SELECT 1 FROM securities), EXISTS (SELECT 1 FROM company_materials)"
        ).fetchone()
    except sqlite3.DatabaseError:
        raise PublicDataError("core が SQLite として開けない") from None
    if not all(found):
        raise PublicDataError("core に会社の材料が無い")


@dataclass(frozen=True)
class _CheckedCore:
    data_id: str
    manifest: dict[str, Any]
    raw: bytes


def _check_core(db_gz: object, manifest_json: object) -> _CheckedCore:
    manifest = _parse_manifest(manifest_json)
    # 版の照合は、表と列の照合より先にする。版が違えば列も違うのが普通で、列の失敗にすると版の違いと見分けられない
    expected = expected_from_env()["market"]
    head = {part for part in manifest["schema_head"].split(",") if part}
    if manifest["format"] != MANIFEST_FORMAT or not expected or head != expected:
        raise PublicDataVersionError(_VERSION_MESSAGE)
    raw = _gunzip(db_gz, "core ")
    conn = _open_memory(raw, "core ")
    try:
        _check_tables(conn, CORE_TABLES, "core ")
        _require_materials(conn)
    finally:
        conn.close()
    return _CheckedCore(manifest["data_id"], manifest, raw)


def _drop_engine() -> None:
    _worker_entry()._drop_engine()


def _session() -> Session:
    session: Session = _worker_entry()._session()
    return session


# ---- core ----


def check_core(db_gz: bytes, manifest_json: str) -> str:
    """core を置く前の検査だけ（何も書かない）。通れば `data_id` を返す。失敗は `PublicDataError`。

    gzip を解き（解いた後が 64 MiB を超えたら失敗）、SQLite として開けること・表と列が許可リストと同じこと・
    manifest の `format` が読める番号で `schema_head` が一式の `schema_heads.json` の market の版と合うこと・
    `securities` と `company_materials` に行があることを確かめる。
    """
    return _check_core(db_gz, manifest_json).data_id


def _complete_schema(path: Path, schema_head: str) -> None:
    """core の DB に、版の表と facts の表（モデルの定義のまま・空）を足し、候補の 2 表をモデルの定義に作り直す。

    アプリの版の照合（`schema_heads.check_against`）が `alembic_version` を読むのと、`load_facts_part` が足す先に要る。
    """
    from src.storage.models import Base

    engine = create_engine(f"sqlite:///{path.as_posix()}")
    try:
        device = [Base.metadata.tables[name] for name in _DEVICE_TABLES]
        Base.metadata.drop_all(engine, tables=device)
        facts = [Base.metadata.tables[name] for name in FACTS_TABLES]
        Base.metadata.create_all(engine, tables=[*facts, *device], checkfirst=True)
    finally:
        engine.dispose()
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL, "
            "CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num))"
        )
        conn.executemany(
            "INSERT INTO alembic_version (version_num) VALUES (?)",
            [(part,) for part in sorted({p for p in schema_head.split(",") if p})],
        )
        conn.commit()
    finally:
        conn.close()


def place_core(db_gz: bytes, manifest_json: str) -> None:
    """検査（`check_core`）を通してから `market.db` を置き換える。失敗したら今の `market.db` と状態を変えない。

    共有エンジンを捨て、読み込んだ facts と上書きの印を消す（当てていた候補の一式は、置き直した DB には無い）。
    呼ぶ側は、利用者の要求を処理していない間に呼ぶ（Worker の待ち行列）。
    """
    global _state
    checked = _check_core(db_gz, manifest_json)
    path = _market_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    work = path.with_name(path.name + ".new")
    try:
        work.write_bytes(checked.raw)
        _complete_schema(work, checked.manifest["schema_head"])
        _drop_engine()
        os.replace(work, path)
    finally:
        work.unlink(missing_ok=True)
    _state = _State(
        data_id=checked.data_id,
        manifest=checked.manifest,
        core_state=_state.core_state,
        overlay_error=_state.overlay_error,
    )


# ---- facts ----


def facts_needed(method: str, target: str) -> str:
    """この要求の前に読み込む facts の分割の番号（JSON の配列。要らなければ `[]`）。

    `GET /holdings/{ticker}` と、その下の `/prompt`・`/filings`・`/thesis`・`/thesis/prompt`（クエリは無視）で、
    その銘柄の会社の行がまだ読み込まれていなければ、CIK の分割の番号を返す。比べの画面と本文（`/compare/{other}`・
    `/compare/{other}/prompt`）では 2 銘柄ぶん（同じ分割なら 1 つ）。core に無い・CIK が無い銘柄の分は含めない。
    """
    if method.upper() != "GET" or not _state.data_id:
        return "[]"
    parts = [facts_part(cik) for cik in _target_ciks(target) if not _is_loaded(cik)]
    return json.dumps(list(dict.fromkeys(parts)))


def _target_ciks(target: str) -> list[int]:
    """`facts_needed` の対象の画面が使う会社の CIK（画面の順。対象の画面でない・core に無い銘柄は含めない）。"""
    found = _DETAIL_RE.fullmatch(target.split("?", 1)[0].split("#", 1)[0])
    if found is None:
        return []
    tickers = [unquote(raw) for raw in found.groups() if raw is not None]
    from src.storage.securities_repo import cik_for_symbol

    ciks: list[int] = []
    try:
        with _session() as session:
            for ticker in tickers:
                cik = cik_for_symbol(session, ticker)
                if cik is None and ticker != ticker.upper():
                    cik = cik_for_symbol(session, ticker.upper())
                if cik is not None:
                    ciks.append(cik)
    except SQLAlchemyError:
        return []
    return ciks


def _is_loaded(cik: int) -> bool:
    return cik in _state.loaded_ciks or facts_part(cik) in _state.whole_parts


def is_facts_missing(cik: int) -> bool:
    """この会社の facts（財務の値と 8-K の一覧）を、まだ読めていないか。通信が切れているときに起きる。

    公開データを置いていないとき（PC のサーバー・手元の DB）は、いつも False。
    """
    return bool(_state.data_id) and not _is_loaded(cik)


def load_facts_part(part: int, db_gz: bytes, data_id: str, target: str = "") -> None:
    """facts の分割 1 つから、`target` の画面が使う会社の行だけを、`market.db` の facts の表へ足す。

    分割には約 130 社・4 万行が入っていて、全部を足すと詳細の画面の初回が遅い（2026-12-31 に本物のデータで測った）。
    `target` が空・この分割の会社が無いときは、まだ足していない会社の全部を足す。同じ会社を 2 度足さない。

    取り始めたときの `data_id` が今の core と違えば `PublicDataError`（M5）。分割の sha256 が今の manifest と合わないもの・
    表や列が許可リストと違うものも読み込まない。足すのは 1 つのトランザクションで、失敗したら何も足さない。
    """
    if type(part) is not int or not 0 <= part < FACTS_PARTS:
        raise PublicDataError("facts の分割の番号が範囲外")
    if not _state.data_id:
        raise PublicDataError(_NO_CORE)
    if data_id != _state.data_id:
        raise PublicDataError("公開データの版が替わったので、取った facts は読み込まない")
    wanted = {cik for cik in _target_ciks(target) if facts_part(cik) == part}
    missing = {cik for cik in wanted if not _is_loaded(cik)}
    if part in _state.whole_parts or (wanted and not missing):
        return
    body = _as_bytes(db_gz, "facts ")
    entry = _state.manifest["files"].get(facts_file_name(part))
    expected = entry.get("sha256") if isinstance(entry, dict) else None
    if hashlib.sha256(body).hexdigest() != expected:
        raise PublicDataError("facts の sha256 が、今の manifest と合わない")
    raw = _gunzip(body, "facts ")
    check = _open_memory(raw, "facts ")
    try:
        _check_tables(check, FACTS_TABLES, "facts ")
    finally:
        check.close()
    path = _market_path()
    work = path.with_name(f"facts-{part:02d}.tmp")
    try:
        work.write_bytes(raw)
        _insert_facts(path, work, only=missing, skip=_state.loaded_ciks)
    finally:
        work.unlink(missing_ok=True)
    _state.loaded_parts.add(part)
    if missing:
        _state.loaded_ciks.update(missing)
    else:
        _state.whole_parts.add(part)


def _insert_facts(market: Path, part_db: Path, *, only: set[int], skip: set[int]) -> None:
    """`only` の会社の行だけを足す。空なら、`skip`（もう足した会社）のほかの全部。"""
    ciks = sorted(only or skip)
    where = f"cik {'IN' if only else 'NOT IN'} ({', '.join('?' * len(ciks))})"
    conn = sqlite3.connect(market, timeout=30)
    try:
        conn.execute("ATTACH DATABASE ? AS part", (str(part_db),))
        try:
            for table, columns in FACTS_TABLES.items():
                names = ", ".join(_quoted(column) for column in columns)
                conn.execute(
                    f"INSERT INTO main.{_quoted(table)} ({names}) SELECT {names} FROM part.{_quoted(table)} WHERE {where}",
                    ciks,
                )
            conn.commit()
        except sqlite3.Error:
            conn.rollback()
            raise
        finally:
            conn.execute("DETACH DATABASE part")
    except sqlite3.Error:
        raise PublicDataError("facts を読み込めない") from None
    finally:
        conn.close()


# ---- 上書き ----


def pick_overlay(manifest_bytes: bytes) -> str:
    """置き場③の manifest を検査し、版の項目（`trade_date`・`fetched_at`・`base_data_id`・`file`・`sha256`・`rows`）の
    JSON を返す（置き場③に置く版は 1 つだけ）。

    形式の番号が違えば `OverlayFormatError`（決まった文言）。壊れていれば `OverlayError`。core をまだ置いていなければ
    `OverlayError`。
    """
    if not _state.data_id:
        raise OverlayError(_NO_CORE)
    try:
        version = candidate_overlay.parse_manifest(manifest_bytes)
    except OverlayFormatError:
        raise OverlayFormatError(_FORMAT_MESSAGE) from None
    return json.dumps(
        {
            "trade_date": version.trade_date.isoformat(),
            "fetched_at": version.fetched_at.isoformat(timespec="seconds"),
            "base_data_id": version.base_data_id,
            "file": version.file,
            "sha256": version.sha256,
            "rows": version.rows,
        }
    )


def _parse_version(version_json: str) -> candidate_overlay.OverlayManifest:
    """`pick_overlay` が返す形の JSON を、manifest の検査（`parse_manifest`）と同じ規則で読む。"""
    try:
        item = json.loads(version_json)
    except (ValueError, TypeError, RecursionError):
        raise OverlayError("上書きの版の情報が JSON として読めない") from None
    if not isinstance(item, dict):
        raise OverlayError("上書きの版の情報が JSON のオブジェクトでない")
    wrapped = json.dumps({"format": candidate_overlay.OVERLAY_FORMAT, **item}).encode("utf-8")
    return candidate_overlay.parse_manifest(wrapped)


def _apply_overlay(data: bytes, version_json: str, source: str) -> str:
    if not _state.data_id:
        raise OverlayError(_NO_CORE)
    if source not in ("fresh", "device"):
        raise OverlayError("上書きの出どころが fresh でも device でもない")
    version = _parse_version(version_json)
    if not isinstance(data, bytes | bytearray | memoryview):
        raise OverlayError("上書きがバイト列でない")
    body = bytes(data)
    if hashlib.sha256(body).hexdigest() != version.sha256:
        raise OverlayError("上書きの本体の sha256 が、版の sha256 と合わない")
    overlay = candidate_overlay.parse_overlay(body)
    if overlay.base_data_id != version.base_data_id:
        raise OverlayError("上書きの base_data_id が、版の base_data_id と合わない")
    if overlay.trade_date != version.trade_date:
        raise OverlayError("上書きの trade_date が、版の trade_date と合わない")
    if len(overlay.rows) != version.rows:
        raise OverlayError("上書きの行の数が、版の rows と合わない")
    with _session() as session:
        candidates_repo.replace_set(session, overlay)
    _state.overlay_trade_date = overlay.trade_date
    _state.overlay_rules = overlay.rules_version
    _state.market = overlay.market
    _state.valuation = (
        None
        if overlay.valuation is None
        else {(row.symbol, row.cik): row.share for row in overlay.valuation}
    )
    _state.overlay_source = source
    return json.dumps({"trade_date": overlay.trade_date.isoformat(), "rows": len(overlay.rows)})


def apply_overlay(data: bytes, version_json: str, source: str) -> str:
    """上書き（候補の一式）を検査して、候補の表に当てる。戻り値は `{trade_date, rows}` の JSON。

    `source` は `"fresh"`（置き場③から取った）か `"device"`（端末に封じて置いたもの）。本体を `parse_overlay` で検査し、
    **版の項目と本体が合うこと**（本体の sha256・`base_data_id`・`trade_date`・行の数）を確かめてから、前の一式と
    入れ替える。一式の `base_data_id` が今の core の `data_id` と違っても当てる（元の版の違いは画面が見る）。
    `fetched_at` は版だけが持つ表示用の項目で、本体とは照らさない。
    失敗は `OverlayError`（決まった文言。内部の例外は連鎖に残さない。M6）で、何も変えない。
    """
    failure = ""
    try:
        return _apply_overlay(data, version_json, source)
    except OverlayError as error:
        failure = str(error)
    except Exception:
        failure = _APPLY_FAILED
    raise OverlayError(failure)


def clear_overlay() -> None:
    """当てた候補の一式を消す。失敗は `OverlayError`。"""
    failure = ""
    try:
        if not _state.data_id:
            raise OverlayError(_NO_CORE)
        with _session() as session:
            candidates_repo.clear_set(session)
    except OverlayError as error:
        failure = str(error)
    except Exception:
        failure = _CLEAR_FAILED
    if failure:
        raise OverlayError(failure)
    _state.overlay_trade_date = None
    _state.overlay_rules = ""
    _state.market = None
    _state.valuation = None
    _state.overlay_source = "none"


# ---- 市場の数字 ----


def current_market() -> tuple[date, MarketFigures] | None:
    """使っている候補の一式の（取引日, 市場の数字）。無ければ None（前の形式の一式・ブラウザの外）。"""
    if _state.overlay_trade_date is None or _state.market is None:
        return None
    return _state.overlay_trade_date, _state.market


def current_valuation(symbol: str, cik: int | None) -> tuple[date, int | None] | None:
    """使っている候補の一式の（取引日, 値段の高さの割合）。その会社の値が無ければ、割合が None。

    値段の高さの入った一式が無ければ None（前の形式の一式・ブラウザの外）。
    """
    if _state.overlay_trade_date is None or _state.valuation is None:
        return None
    share = None if cik is None else _state.valuation.get((symbol, cik))
    return _state.overlay_trade_date, share


def has_overlay() -> bool:
    """候補の一式を当ててあるか（開いた直後の読み込み中・置き場③に届かず控えも無いときは偽）。"""
    return _state.overlay_trade_date is not None


# ---- 合図の説明の数字 ----


def set_guides(data: bytes) -> None:
    """置き場③の `guides.json` を検査して持つ。外れたら何も持たずに `GuidesError`。"""
    global _guides
    _guides = None
    _guides = parse_guides(data)


def current_guides() -> Guides | None:
    """持っている合図の説明の数字。読めていなければ（ブラウザの外では常に）`None`。"""
    return _guides


# ---- 候補の答え合わせの集計 ----


def set_followup(data: bytes) -> None:
    """置き場③の `followup-summary.json` を検査して持つ。外れたら何も持たずに `OverlayError`。"""
    global _followup
    _followup = None
    _followup = parse_summary(data)


def current_followup() -> Summary | None:
    """持っている答え合わせの集計。読めていなければ（ブラウザの外では常に）`None`。"""
    return _followup


# ---- 状態の知らせ ----


def set_fetch_state(kind: str, value: str) -> None:
    """Worker が通信の結果を知らせる。使っている上書きの出どころと、取れなかった理由は別々に持つ。

    `kind` と `value` の組:
    - `"core"`: `fresh`（今取れた版）・`fallback`（取れず、端末の前の版）
    - `"overlay_source"`: `fresh`・`device`・`none`
    - `"overlay_error"`: 空文字・`auth`・`unreachable`・`waiting`・`format`（置き場③の形式が読めない）
    """
    allowed = {"core": _CORE_STATES, "overlay_source": _OVERLAY_SOURCES, "overlay_error": _OVERLAY_ERRORS}
    if kind not in allowed or value not in allowed[kind]:
        raise ValueError("kind か value の値が違います")
    setattr(_state, kind if kind != "core" else "core_state", value)


def _parse_now(now_iso: str) -> datetime:
    """ISO 8601 の日時を naive UTC にする（時差が無ければ UTC とみなす）。"""
    try:
        moment = datetime.fromisoformat(now_iso)
        if moment.tzinfo is not None:
            moment = moment.astimezone(UTC).replace(tzinfo=None)  # 範囲の端では桁あふれ（OverflowError）する
    except (TypeError, ValueError, OverflowError):
        raise PublicDataError("now_iso が ISO 8601 の日時でない") from None
    return moment


def _close_utc(day: date) -> datetime:
    """`day` の現地 16:30（米国東部。夏時間を含む）を naive UTC にしたもの。"""
    local_close = datetime.combine(day, _SESSION_CLOSE)
    for offset in (-4, -5):
        candidate = local_close - timedelta(hours=offset)
        if new_york_offset_hours(candidate) == offset:
            return candidate
    return local_close + timedelta(hours=5)


def _sec_is_stale(sec_through: object, expected: date) -> bool:
    """`sec_through` が T（`expected`）から取引日で 3 日以上古いか。

    `place_core` の検査（`_parse_manifest`）を通った値は範囲内だが、ありえない日付（読めない・2000 年より前・
    T より先・桁あふれ）が万一入っていても、例外にせず偽にする（画面全体を開けなくしない）。
    """
    try:
        day = date.fromisoformat(str(sec_through))
        if not _MIN_DAY <= day <= expected:
            return False
        return len(trading_days(day, expected)) >= _STALE_SEC_TRADING_DAYS
    except (ValueError, OverflowError):
        return False


def data_status(now_iso: str) -> str:
    """画面の知らせの材料（JSON。判断 20・24）。core をまだ置いていなければ `PublicDataError`。

    - `expected_trading_day`: T＝足が確定しているはずの最新の取引日（休場日の規則から決める。端末が SPY を取れているかに頼らない）
    - `stale_prices`: 使っている上書きの `trade_date` が T より古く、かつ T の引け（現地 16:30）から 6 時間たっている。
      上書きを使っていないとき（取引日が分からない）は偽（別の知らせ〔`overlay_source` が `none`〕が出る）。
      `overlay_error`（`waiting`・`format` を含む）とは独立
    - `old_rules`: 使っている上書きが、今と違う版の候補の決まりで作ったもの（決まりを変えて配った後、次の更新まで）
    - `stale_sec`: 公開データの `sec_through` が、T から取引日で 3 日以上古い。`sec_through` が無ければ偽
    """
    if not _state.data_id:
        raise PublicDataError(_NO_CORE)
    now = _parse_now(now_iso)
    expected = expected_bar_date(now)
    used = _state.overlay_trade_date
    stale_prices = used is not None and used < expected and now >= _close_utc(expected) + _STALE_PRICES_AFTER
    sec_through = _state.manifest.get("sec_through")
    stale_sec = sec_through is not None and _sec_is_stale(sec_through, expected)
    return json.dumps(
        {
            "data_id": _state.data_id,
            "built_at": _state.manifest["built_at"],
            "sec_through": sec_through,
            "core_state": _state.core_state,
            "overlay_source": _state.overlay_source,
            "overlay_error": _state.overlay_error,
            "overlay_trade_date": None if used is None else used.isoformat(),
            "expected_trading_day": expected.isoformat(),
            "stale_prices": stale_prices,
            "old_rules": used is not None and _state.overlay_rules != CANDIDATES_VERSION,
            "stale_sec": stale_sec,
            "quarantined": len(_state.manifest["quarantined"]),
        },
        ensure_ascii=False,
    )


def latest_quarantined(cik: int) -> tuple[str, str] | None:
    """その CIK の最新の提出が検疫中なら `(様式, 提出日)`（銘柄の詳細の知らせの材料。P3 Task 10）。

    manifest の `quarantined` にその CIK の提出があり、その提出日が、読み込み済みの提出メタ（`submission_meta`）の
    最新の提出日より古くない（同じ日を含む）ときだけ。公開データをまだ置いていないときは `None`。
    """
    if not _state.data_id:
        return None
    entries = [
        entry
        for entry in _state.manifest.get("quarantined", [])
        if isinstance(entry, dict) and entry.get("cik") == cik and isinstance(entry.get("filed"), str)
    ]
    if not entries:
        return None
    newest = max(entries, key=lambda entry: str(entry["filed"]))
    filed = str(newest["filed"])[:10]
    try:
        with _session() as session:
            row = session.execute(
                text("SELECT MAX(filing_date) FROM submission_meta WHERE cik = :cik"), {"cik": cik}
            ).scalar()
    except (SQLAlchemyError, RuntimeError, ValueError):
        row = None
    if row is not None and str(row)[:10] > filed:
        return None  # もっと新しい提出が、検疫に入らず取り込まれている
    return str(newest.get("form") or "—"), filed
