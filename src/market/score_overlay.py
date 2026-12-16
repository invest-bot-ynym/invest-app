"""株価なしの採点と、上書き（P3 Task 3。判断 3・4・24。不変条件 M2・M5）。

公開の置き場に出す採点は「株価なし」の結果にする。株価で値が変わった行だけを
「上書き」として private の置き場③へ置き、ブラウザが core に当てる。

上書きは、**採点の関数を 2 回流して差分を取って作る**（株価なしの行 → 株価つきの行）。
「株価なしならこの列はこうなる」を別のコードで再現しないので、採点の式の正本は
今の採点の関数（`scoring_run`）だけ。

⚠ 上書きに入れる列は `OVERLAY_COLUMNS` の 8 列だけ。終値・日足・指標の原値・財務の 3 軸の点数・
丸め前の値（`base_exact`）は置かない（M2。Twelve Data の規約で、公開の場所に株価と株価から作った
値を置かないため）。上書きを当てた行の `base_exact` は NULL にする。
⚠ このモジュールの先頭の import は軽い（標準ライブラリ・SQLAlchemy・列挙だけ）。ブラウザの中の
Python も `parse_overlay`・`apply_overlay` を読むので、採点側（`scoring_run` など）の import は
それを使う関数の中で行う。
"""

import gzip
import hashlib
import io
import json
import logging
import re
import sys
import zlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import bindparam, func, select, update
from sqlalchemy.orm import Session

from src.market.us_market_calendar import expected_bar_date
from src.scoring.metric_spec import Axis
from src.scoring.strategy_spec import ScoreKind, ScoreStatus
from src.storage.models import PriceSelection, ScreeningRun, ScreeningScore

if TYPE_CHECKING:
    from src.market.price_metric_inputs import PriceMetricSnapshot

logger = logging.getLogger(__name__)

OVERLAY_FORMAT = 1
MAX_OVERLAY_ROWS = 5000
# 解いた後の大きさの上限（圧縮爆弾を避ける。上書きの本体は 8 MiB に収まる大きさ）
MAX_OVERLAY_BYTES = 8 * 1024 * 1024
# 置き場③に置く版の数（今の版と、置き場①でいま配っている公開データに合う版）。判断 24
MAX_OVERLAY_VERSIONS = 2
# 株価で値が変わりうる列だけ（判断 4）
OVERLAY_COLUMNS = (
    "status",
    "final",
    "risk_total",
    "valuation_score",
    "technical_score",
    "insufficient_axes",
    "not_acquired_axes",
    "out_of_scope_axes",
)
# 株価なしの行に戻すときに控える列（上書きの列と、丸め前の値）
_PRISTINE_COLUMNS = (*OVERLAY_COLUMNS, "base_exact")
# 価格取得の候補のうち fetch_failed を許す割合の上限（5%）
_MAX_FAILED_PERCENT = 5

_SCORE_KINDS = frozenset(kind.value for kind in ScoreKind)
_STATUSES = frozenset(status.value for status in ScoreStatus)
_AXES = frozenset(axis.value for axis in Axis)
_POINT_COLUMNS = ("final", "valuation_score", "technical_score")
_AXIS_COLUMNS = ("insufficient_axes", "not_acquired_axes", "out_of_scope_axes")
_ROW_KEYS = frozenset({"security_id", "score_kind", *OVERLAY_COLUMNS})
_BODY_KEYS = frozenset({"format", "base_data_id", "trade_date", "fetched_at", "rows"})
_VERSION_KEYS = frozenset(
    {"trade_date", "fetched_at", "base_data_id", "base_rows_sha256", "file", "sha256", "rows"}
)
_DATA_ID_RE = re.compile(r"[0-9a-f]{16}")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_FILE_RE = re.compile(r"overlay-[0-9a-f]{16}\.json\.gz")
_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_DATETIME_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}")

MANIFEST_NAME = "manifest.json"

RowKey = tuple[int, str]
Row = Mapping[str, object]


class OverlayError(ValueError):
    """上書き・その一覧が、決めた形・範囲に合わない（または、当てられない）。"""


@dataclass(frozen=True)
class Overlay:
    """検査を通った上書きの本体。`rows` は鍵 `(security_id, score_kind)` → `OVERLAY_COLUMNS` の値。"""

    base_data_id: str
    trade_date: date
    fetched_at: datetime
    rows: Mapping[RowKey, Row]


@dataclass(frozen=True)
class OverlayVersion:
    """置き場③の `manifest.json` の 1 版（判断 24）。`file` は `overlay-<16 桁の 16 進>.json.gz`。"""

    trade_date: date
    fetched_at: datetime
    base_data_id: str
    base_rows_sha256: str
    file: str
    sha256: str
    rows: int


# ---------------------------------------------------------------------------
# 値の検査（解析・組み立ての両方が使う）
# ---------------------------------------------------------------------------


def _is_int(value: object) -> bool:
    """bool・小数・文字列を整数として通さない。"""
    return type(value) is int


def _is_int_in(value: object, low: int, high: int) -> bool:
    """`low` 以上 `high` 以下の整数か（bool・小数・文字列は通さない）。"""
    return isinstance(value, int) and type(value) is int and low <= value <= high


def _check_axes(value: object, name: str) -> None:
    if not isinstance(value, str):
        raise OverlayError(f"{name} が文字列でない")
    if value == "":
        return
    parts = value.split(",")
    if any(part not in _AXES for part in parts) or len(set(parts)) != len(parts):
        raise OverlayError(f"{name} が 5 つの軸の名前をカンマでつないだ形でない")


def _checked_columns(row: Mapping[str, Any]) -> dict[str, object]:
    """`OVERLAY_COLUMNS` の型と範囲を確かめ、その 8 列だけの dict を返す。"""
    try:
        values = {name: row[name] for name in OVERLAY_COLUMNS}
    except KeyError as exc:
        raise OverlayError(f"列が足りない: {exc.args[0]}") from None
    status = values["status"]
    if not isinstance(status, str) or status not in _STATUSES:
        raise OverlayError("status が知らない状態の名前")
    for name in _POINT_COLUMNS:
        point = values[name]
        if point is not None and not _is_int_in(point, 0, 100):
            raise OverlayError(f"{name} が 0〜100 の整数か null でない")
    if not _is_int_in(values["risk_total"], -30, 0):
        raise OverlayError("risk_total が -30〜0 の整数でない")
    for name in _AXIS_COLUMNS:
        _check_axes(values[name], name)
    return values


def _checked_data_id(value: object, name: str = "base_data_id") -> str:
    if not isinstance(value, str) or not _DATA_ID_RE.fullmatch(value):
        raise OverlayError(f"{name} が 16 桁の 16 進でない")
    return value


def _checked_sha256(value: object, name: str) -> str:
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise OverlayError(f"{name} が 64 桁の 16 進でない")
    return value


def _parse_date(value: object, name: str) -> date:
    if not isinstance(value, str) or not _DATE_RE.fullmatch(value):
        raise OverlayError(f"{name} が YYYY-MM-DD でない")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise OverlayError(f"{name} が存在しない日付") from None


def _parse_datetime(value: object, name: str) -> datetime:
    if not isinstance(value, str) or not _DATETIME_RE.fullmatch(value):
        raise OverlayError(f"{name} が YYYY-MM-DDTHH:MM:SS（UTC）でない")
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        raise OverlayError(f"{name} が存在しない日時") from None


def _format_datetime(value: datetime) -> str:
    if value.tzinfo is not None:
        raise OverlayError("日時は時差なし（naive UTC）で渡す")
    return value.isoformat(timespec="seconds")


def _checked_rows_count(value: object) -> int:
    if not isinstance(value, int) or not _is_int_in(value, 0, MAX_OVERLAY_ROWS):
        raise OverlayError(f"rows が 0〜{MAX_OVERLAY_ROWS} の整数でない")
    return value


# ---------------------------------------------------------------------------
# JSON の読み書き
# ---------------------------------------------------------------------------


def _no_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise OverlayError("JSON のキーが重複している")
        result[key] = value
    return result


def _reject_constant(name: str) -> object:
    raise OverlayError("JSON に NaN・Infinity は使えない")


def _loads(raw: bytes, what: str) -> object:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise OverlayError(f"{what}が UTF-8 でない") from None
    try:
        return json.loads(
            text, object_pairs_hook=_no_duplicate_keys, parse_constant=_reject_constant
        )
    except OverlayError:
        raise
    except (ValueError, RecursionError):
        raise OverlayError(f"{what}が JSON として読めない") from None


def _canonical(obj: object) -> bytes:
    """正規の JSON（キーを並べ・空白なし・NaN なし）。"""
    return json.dumps(
        obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _key_sort(key: RowKey) -> tuple[int, str]:
    return (key[0], key[1])


# ---------------------------------------------------------------------------
# 公開中の行・ハッシュ
# ---------------------------------------------------------------------------


def published_rows(session: Session) -> dict[RowKey, dict[str, object]]:
    """公開中の run の行。鍵は `(security_id, score_kind)`。値は `OVERLAY_COLUMNS` と `base_exact`。

    ⚠ 実体（ORM の行）ではなく列を読む。上書きを当てた直後に呼んでも、同じセッションの
    古い値を返さない。
    """
    rows = session.execute(
        select(
            ScreeningScore.security_id,
            ScreeningScore.score_kind,
            *(getattr(ScreeningScore, name) for name in _PRISTINE_COLUMNS),
        )
        .join(ScreeningRun, ScreeningRun.id == ScreeningScore.run_id)
        .where(ScreeningRun.status == "published")
    ).all()
    return {
        (row[0], row[1]): dict(zip(_PRISTINE_COLUMNS, row[2:], strict=True)) for row in rows
    }


def rows_sha256(rows: Mapping[RowKey, Row]) -> str:
    """行の集まりの sha256（鍵の順に並べた正規の JSON）。株価なしの行の同一性を確かめる（M5）。"""
    ordered = [[key[0], key[1], dict(rows[key])] for key in sorted(rows, key=_key_sort)]
    return hashlib.sha256(_canonical(ordered)).hexdigest()


# ---------------------------------------------------------------------------
# 上書きを作る
# ---------------------------------------------------------------------------


def _group_rows(rows: Mapping[RowKey, Row]) -> list[dict[str, object]]:
    return [
        {"security_id": key[0], "score_kind": key[1], **rows[key]}
        for key in sorted(rows, key=_key_sort)
    ]


def build_overlay(
    base: Mapping[RowKey, Row],
    priced: Mapping[RowKey, Row],
    *,
    base_data_id: str,
    trade_date: date,
    fetched_at: datetime,
) -> bytes:
    """株価なしの行（`base`）と株価つきの行（`priced`）を比べ、違う行だけを上書きにする。

    比べるのは `OVERLAY_COLUMNS` だけ。2 つの鍵の集合が違えば `ValueError`（どちらかの採点が
    欠けている）。戻り値は正規の JSON を `gzip(mtime=0)` にしたバイト列（同じ入力から同じ値）。
    """
    if set(base) != set(priced):
        raise ValueError("株価なしの行と株価つきの行の鍵の集合が違う")
    _checked_data_id(base_data_id)
    if not isinstance(trade_date, date) or isinstance(trade_date, datetime):
        raise OverlayError("trade_date は date で渡す")
    changed: dict[RowKey, dict[str, object]] = {}
    for key in base:
        base_columns = {name: base[key][name] for name in OVERLAY_COLUMNS}
        priced_columns = _checked_columns(priced[key])
        if base_columns != priced_columns:
            changed[key] = priced_columns
    if len(changed) > MAX_OVERLAY_ROWS:
        raise OverlayError(f"上書きの行が上限（{MAX_OVERLAY_ROWS}）を超える: {len(changed)}")
    body = {
        "format": OVERLAY_FORMAT,
        "base_data_id": base_data_id,
        "trade_date": trade_date.isoformat(),
        "fetched_at": _format_datetime(fetched_at),
        "rows": _group_rows(changed),
    }
    return gzip.compress(_canonical(body), compresslevel=9, mtime=0)


# ---------------------------------------------------------------------------
# 上書きを読む（外から来る入力。厳しく検査する）
# ---------------------------------------------------------------------------


def _as_bytes(data: object, what: str) -> bytes:
    """バイト列（`bytes`・`bytearray`・`memoryview`）を `bytes` にする。ブラウザ（Pyodide）の `to_py()` は
    memoryview を返す。それ以外は `OverlayError`。"""
    if not isinstance(data, bytes | bytearray | memoryview):
        raise OverlayError(f"{what}がバイト列でない")
    return bytes(data)


def _decompress(data: bytes | bytearray | memoryview) -> bytes:
    raw_bytes = _as_bytes(data, "上書き")
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(raw_bytes)) as stream:
            raw = stream.read(MAX_OVERLAY_BYTES + 1)
    except (OSError, EOFError, zlib.error):
        raise OverlayError("上書きが gzip として読めない") from None
    if len(raw) > MAX_OVERLAY_BYTES:
        raise OverlayError(f"上書きを解いた後が {MAX_OVERLAY_BYTES} バイトを超える")
    return raw


def parse_overlay(data: bytes | bytearray | memoryview, *, today: date | None = None) -> Overlay:
    """上書きの本体を検査して読む。形・型・範囲のどれかが外れたら `OverlayError`。

    `today` は「未来の取引日」を弾く基準（既定は UTC の今日。試験で差し替える）。
    """
    body = _loads(_decompress(data), "上書き")
    if not isinstance(body, dict) or set(body) != _BODY_KEYS:
        raise OverlayError("上書きの欄が決めた形と違う")
    if not _is_int(body["format"]) or body["format"] != OVERLAY_FORMAT:
        raise OverlayError("上書きの format が違う")
    base_data_id = _checked_data_id(body["base_data_id"])
    trade_date = _parse_date(body["trade_date"], "trade_date")
    limit = today if today is not None else datetime.now(UTC).date()
    if trade_date > limit:
        raise OverlayError("trade_date が未来")
    fetched_at = _parse_datetime(body["fetched_at"], "fetched_at")
    raw_rows = body["rows"]
    if not isinstance(raw_rows, list):
        raise OverlayError("rows が配列でない")
    if len(raw_rows) > MAX_OVERLAY_ROWS:
        raise OverlayError(f"rows が上限（{MAX_OVERLAY_ROWS}）を超える")
    rows: dict[RowKey, Row] = {}
    for raw in raw_rows:
        if not isinstance(raw, dict) or set(raw) != _ROW_KEYS:
            raise OverlayError("行の欄が決めた形と違う")
        security_id = raw["security_id"]
        if not (_is_int(security_id) and security_id >= 1):
            raise OverlayError("security_id が 1 以上の整数でない")
        score_kind = raw["score_kind"]
        if not isinstance(score_kind, str) or score_kind not in _SCORE_KINDS:
            raise OverlayError("score_kind が 3 つのスコアの名前でない")
        key = (security_id, score_kind)
        if key in rows:
            raise OverlayError("同じ行が 2 回ある")
        rows[key] = _checked_columns(raw)
    return Overlay(
        base_data_id=base_data_id, trade_date=trade_date, fetched_at=fetched_at, rows=rows
    )


# ---------------------------------------------------------------------------
# 上書きの一覧（置き場③の manifest.json）
# ---------------------------------------------------------------------------


def build_overlay_manifest(versions: Sequence[OverlayVersion]) -> bytes:
    """置き場③の `manifest.json`（新しい版を先頭に、`MAX_OVERLAY_VERSIONS` まで）。"""
    if len(versions) > MAX_OVERLAY_VERSIONS:
        raise OverlayError(f"版は {MAX_OVERLAY_VERSIONS} つまで")
    items = []
    for version in versions:
        item = _version_to_json(version)
        _version_from_json(item)  # 作った一覧が、読む側の検査を通ることを確かめる
        items.append(item)
    return _canonical({"format": OVERLAY_FORMAT, "versions": items})


def _version_to_json(version: OverlayVersion) -> dict[str, object]:
    return {
        "trade_date": version.trade_date.isoformat(),
        "fetched_at": _format_datetime(version.fetched_at),
        "base_data_id": version.base_data_id,
        "base_rows_sha256": version.base_rows_sha256,
        "file": version.file,
        "sha256": version.sha256,
        "rows": version.rows,
    }


def _version_from_json(item: object) -> OverlayVersion:
    if not isinstance(item, dict) or set(item) != _VERSION_KEYS:
        raise OverlayError("版の欄が決めた形と違う")
    file = item["file"]
    if not isinstance(file, str) or not _FILE_RE.fullmatch(file):
        raise OverlayError("file が overlay-<16 桁の 16 進>.json.gz の形でない")
    return OverlayVersion(
        trade_date=_parse_date(item["trade_date"], "trade_date"),
        fetched_at=_parse_datetime(item["fetched_at"], "fetched_at"),
        base_data_id=_checked_data_id(item["base_data_id"]),
        base_rows_sha256=_checked_sha256(item["base_rows_sha256"], "base_rows_sha256"),
        file=file,
        sha256=_checked_sha256(item["sha256"], "sha256"),
        rows=_checked_rows_count(item["rows"]),
    )


def parse_overlay_manifest(data: bytes | bytearray | memoryview) -> tuple[OverlayVersion, ...]:
    """置き場③の `manifest.json` を検査して読む。外れたら `OverlayError`。"""
    body = _loads(_as_bytes(data, "上書きの一覧"), "上書きの一覧")
    if not isinstance(body, dict) or set(body) != {"format", "versions"}:
        raise OverlayError("上書きの一覧の欄が決めた形と違う")
    if not _is_int(body["format"]) or body["format"] != OVERLAY_FORMAT:
        raise OverlayError("上書きの一覧の format が違う")
    items = body["versions"]
    if not isinstance(items, list):
        raise OverlayError("versions が配列でない")
    if len(items) > MAX_OVERLAY_VERSIONS:
        raise OverlayError(f"版は {MAX_OVERLAY_VERSIONS} つまで")
    return tuple(_version_from_json(item) for item in items)


# ---------------------------------------------------------------------------
# 上書きを当てる（ブラウザの core。M5）
# ---------------------------------------------------------------------------


def _published_run_id(session: Session) -> int | None:
    return session.execute(
        select(ScreeningRun.id).where(ScreeningRun.status == "published")
    ).scalar_one_or_none()


def _set_rows(
    session: Session, run_id: int, rows: Mapping[RowKey, Row], *, columns: Sequence[str]
) -> None:
    """`rows` の行を、`columns` の値で書く（`base_exact` を含まないときは NULL にする）。"""
    if not rows:
        return
    values: dict[str, Any] = {name: bindparam(f"v_{name}") for name in columns}
    if "base_exact" not in columns:
        values["base_exact"] = None
    statement = (
        update(ScreeningScore)
        .where(
            ScreeningScore.run_id == run_id,
            ScreeningScore.security_id == bindparam("b_security_id"),
            ScreeningScore.score_kind == bindparam("b_score_kind"),
        )
        .values(**values)
    )
    params = []
    for key in sorted(rows, key=_key_sort):
        try:
            row_params = {f"v_{name}": rows[key][name] for name in columns}
        except KeyError as exc:
            raise OverlayError(f"行の列が足りない: {exc.args[0]}") from None
        params.append({"b_security_id": key[0], "b_score_kind": key[1], **row_params})
    session.connection().execute(statement, params)


def restore_pristine(
    session: Session, pristine: Mapping[RowKey, Row]
) -> None:
    """公開中の run の全部の行を、控えた株価なしの行へ戻す（`screening_runs.price_as_of` も空にする）。

    1 つのトランザクション。控えと公開中の run の行の鍵が合わなければ `OverlayError`
    （何も変えない）。
    """
    try:
        run_id = _require_run(session, pristine)
        _set_rows(session, run_id, pristine, columns=_PRISTINE_COLUMNS)
        session.execute(
            update(ScreeningRun).where(ScreeningRun.id == run_id).values(price_as_of=None)
        )
        session.commit()
    except BaseException:
        session.rollback()
        raise
    session.expire_all()


def _require_run(session: Session, pristine: Mapping[RowKey, Row]) -> int:
    run_id = _published_run_id(session)
    if run_id is None:
        raise OverlayError("公開中の採点がない")
    keys = {
        (row[0], row[1])
        for row in session.execute(
            select(ScreeningScore.security_id, ScreeningScore.score_kind).where(
                ScreeningScore.run_id == run_id
            )
        ).all()
    }
    if keys != set(pristine):
        raise OverlayError("株価なしの行の控えと、公開中の採点の行が合わない")
    return run_id


def apply_overlay(
    session: Session,
    overlay: Overlay,
    *,
    data_id: str,
    pristine: Mapping[RowKey, Row],
) -> int:
    """上書きを公開中の run に当てる。当てた行の数を返す。

    `overlay.base_data_id` が今の core の `data_id` と違えば `OverlayError`（違う版に当てない）。
    1 つのトランザクションで、全部の行を `pristine`（株価なしの行）へ戻してから、上書きの行を当て、
    当てた行の `base_exact` を NULL にし、`screening_runs.price_as_of` に `trade_date` を入れる
    （前の上書きの行が残らない）。当てる先の行が無い鍵があれば、全部を取り消して `OverlayError`。

    ⚠ 呼び出す側は、このセッションに未コミットの変更を持たないこと（失敗したときの
    ロールバックで一緒に消える）。
    """
    if overlay.base_data_id != data_id:
        raise OverlayError("上書きの base_data_id が、今の公開データの data_id と違う")
    try:
        run_id = _require_run(session, pristine)
        unknown = [key for key in overlay.rows if key not in pristine]
        if unknown:
            raise OverlayError(f"当てる先の行が無い鍵がある: {len(unknown)} 件")
        _set_rows(session, run_id, pristine, columns=_PRISTINE_COLUMNS)
        _set_rows(session, run_id, overlay.rows, columns=OVERLAY_COLUMNS)
        session.execute(
            update(ScreeningRun)
            .where(ScreeningRun.id == run_id)
            .values(price_as_of=overlay.trade_date)
        )
        session.commit()
    except BaseException:
        session.rollback()
        raise
    session.expire_all()
    return len(overlay.rows)


# ---------------------------------------------------------------------------
# 株価つきの採点（Actions。メモリの中だけ。何も書かない）
# ---------------------------------------------------------------------------


def priced_rows(
    session: Session, *, as_of: datetime, snapshot: "PriceMetricSnapshot"
) -> dict[RowKey, dict[str, object]]:
    """株価つきで採点した全行を、メモリの中だけで作る（DB に書かない・run を作らない）。

    今の採点の経路（`prepare_one` → `score_population` → `to_score_rows`）をそのまま呼ぶ。
    `as_of` は、株価なしの行を作った run の基準日時にそろえる（財務の入力を同じにして、
    差が株価だけから出るようにする）。1 銘柄でも失敗したら `OverlayError`（相対評価は
    母集団全体に依存するので、欠けた母集団で作った差分は誤り）。
    """
    from src.market import scoring_run
    from src.storage.securities_repo import list_eligible_securities

    securities = list_eligible_securities(session)
    prepared = []
    failed = 0
    for security in securities:
        try:
            prepared.append(
                scoring_run.prepare_one(
                    session,
                    security,
                    as_of=as_of,
                    price_metrics=snapshot.metrics_for(security.security_id),
                    rotation_trend_break=snapshot.trend_break_for(security.security_id),
                )
            )
        except ValueError:
            logger.warning("スコアを計算できません: cik=%d", security.cik, exc_info=True)
            failed += 1
    if failed or not prepared:
        raise OverlayError(f"株価つきの採点に失敗した銘柄: {failed} 件（対象 {len(securities)} 件）")
    try:
        score_rows = scoring_run.to_score_rows(scoring_run.score_population(prepared))
    except ValueError as exc:
        raise OverlayError(f"株価つきの母集団の相対評価に失敗した: {exc}") from None
    return {
        (row.security_id, row.score_kind): {
            "status": row.status,
            "final": row.final,
            "risk_total": row.risk_total,
            "valuation_score": row.valuation_score,
            "technical_score": row.technical_score,
            "insufficient_axes": ",".join(row.insufficient_axes),
            "not_acquired_axes": ",".join(row.not_acquired_axes),
            "out_of_scope_axes": ",".join(row.out_of_scope_axes),
        }
        for row in score_rows
    }


# ---------------------------------------------------------------------------
# score-overlay（Actions が毎日流す入口）
# ---------------------------------------------------------------------------


def _read_json_file(path: Path, what: str) -> dict[str, object]:
    try:
        body = _loads(path.read_bytes(), what)
    except OSError:
        raise OverlayError(f"{what}を読めない") from None
    if not isinstance(body, dict):
        raise OverlayError(f"{what}が JSON のオブジェクトでない")
    return body


def _read_base_manifest(path: Path) -> tuple[str, str]:
    """公開データの `manifest.json` から `(data_id, base_rows_sha256)` を読む。"""
    body = _read_json_file(path, "公開データの manifest")
    data_id = _checked_data_id(body.get("data_id"), "data_id")
    return data_id, _checked_sha256(body.get("base_rows_sha256"), "base_rows_sha256")


def _read_published_data_id(path: Path) -> str:
    """置き場①でいま配っている `data/manifest.json` から `data_id` を読む。"""
    body = _read_json_file(path, "置き場①の manifest")
    return _checked_data_id(body.get("data_id"), "data_id")


def _failed_candidates(session: Session, price_run_id: int) -> tuple[int, int]:
    """価格 run で取りに行った候補（`selected` と `fetch_failed`）の `(失敗, 全体)`。

    取りに行っていない候補（`excluded_by_cap`・`not_updated`）は数えない。
    """
    rows = session.execute(
        select(PriceSelection.status, func.count())
        .where(
            PriceSelection.price_run_id == price_run_id,
            PriceSelection.basis == "candidate",
            PriceSelection.status.in_(("selected", "fetch_failed")),
        )
        .group_by(PriceSelection.status)
    ).all()
    counts = {status: count for status, count in rows}
    failed = counts.get("fetch_failed", 0)
    return failed, failed + counts.get("selected", 0)


def _kept_previous_versions(
    previous_dir: Path | None,
    published_data_id: str | None,
    new_version: OverlayVersion,
) -> list[tuple[OverlayVersion, bytes]]:
    """前の置き場③の版のうち、残すもの（判断 24）。

    残すのは、`base_data_id` が置き場①でいま配っている `data_id` と同じ版だけ。新しい版と
    同じ `base_data_id` なら新しい版だけにする。本体が無い・sha256 が合わない版は残さない。
    """
    if previous_dir is None or published_data_id is None:
        return []
    if new_version.base_data_id == published_data_id:
        return []
    try:
        previous = parse_overlay_manifest((previous_dir / MANIFEST_NAME).read_bytes())
    except (OSError, OverlayError):
        print("前の上書きの一覧を読めないので、前の版は残しません", file=sys.stderr)
        return []
    kept: list[tuple[OverlayVersion, bytes]] = []
    for version in previous:
        if version.base_data_id != published_data_id:
            continue
        try:
            body = (previous_dir / version.file).read_bytes()
            overlay = parse_overlay(body)
        except (OSError, OverlayError):
            print(f"前の版 {version.file} を読めないので、残しません", file=sys.stderr)
            continue
        if (
            hashlib.sha256(body).hexdigest() != version.sha256
            or overlay.base_data_id != version.base_data_id
            or len(overlay.rows) != version.rows
        ):
            print(f"前の版 {version.file} が一覧と合わないので、残しません", file=sys.stderr)
            continue
        kept.append((version, body))
        break  # 同じ base_data_id の版は 1 つだけ
    return kept


def run_score_overlay(
    session: Session,
    *,
    out_dir: Path,
    base_manifest: Path,
    previous_dir: Path | None,
    published_manifest: Path | None,
    now: datetime,
) -> int:
    """株価つきで採点し、株価なしの行との差分を上書きとして `out_dir` に書く。終了コードを返す。

    順: ① 手元の株価なしの行のハッシュが、公開データの manifest の `base_rows_sha256` と同じか
    （違えば何も書かず 1。M5）② 価格 run を確かめる ③ 株価つきで採点 ④ 上書きを作る
    ⑤ 前の版のうち、置き場①でいま配っている公開データに合う版を残す。
    `out_dir` には `manifest.json` と上書きのファイル（2 つまで）を書く。どれかが満たされなければ
    何も書かない。⚠ 価格・上書きの中身はログに出さない（件数と日付だけ）。
    """
    from src.market import price_metric_inputs

    try:
        base_data_id, base_rows_hash = _read_base_manifest(base_manifest)
        published_data_id = (
            _read_published_data_id(published_manifest) if published_manifest is not None else None
        )
    except OverlayError as exc:
        print(f"manifest を使えません: {exc}", file=sys.stderr)
        return 1

    # ① 株価なしの行
    base = published_rows(session)
    if not base:
        print("公開中の採点がありません", file=sys.stderr)
        return 1
    if rows_sha256(base) != base_rows_hash:
        print(
            "手元の株価なしの行のハッシュが、公開データの manifest の base_rows_sha256 と違います"
            "（違う版の上に上書きを作らないため、何も書きません）",
            file=sys.stderr,
        )
        return 1

    # ② 価格 run
    snapshot = price_metric_inputs.load_price_metrics(session)
    if snapshot.price_run_id is None or snapshot.evaluation_date is None:
        print(f"価格 run を使えません: {snapshot.missing_reason}", file=sys.stderr)
        return 1
    expected = expected_bar_date(now)
    if snapshot.evaluation_date != expected:
        print(
            f"価格 run の基準の取引日（{snapshot.evaluation_date}）が、"
            f"足が確定しているはずの最新の取引日（{expected}）と違います",
            file=sys.stderr,
        )
        return 1
    failed, total = _failed_candidates(session, snapshot.price_run_id)
    if failed * 100 > _MAX_FAILED_PERCENT * total:
        print(
            f"取りに行った候補 {total} 件のうち fetch_failed が {failed} 件で、"
            f"{_MAX_FAILED_PERCENT}% を超えています",
            file=sys.stderr,
        )
        return 1

    # ③ 株価つきの採点（株価なしの行を作った run の基準日時で）
    as_of = session.execute(
        select(ScreeningRun.as_of).where(ScreeningRun.status == "published")
    ).scalar_one()
    try:
        priced = priced_rows(session, as_of=as_of, snapshot=snapshot)
        # ④ 上書き
        fetched_at = now.replace(microsecond=0)
        body = build_overlay(
            base,
            priced,
            base_data_id=base_data_id,
            trade_date=snapshot.evaluation_date,
            fetched_at=fetched_at,
        )
    except ValueError as exc:  # OverlayError を含む
        print(f"上書きを作れません: {exc}", file=sys.stderr)
        return 1
    digest = hashlib.sha256(body).hexdigest()
    new_version = OverlayVersion(
        trade_date=snapshot.evaluation_date,
        fetched_at=fetched_at,
        base_data_id=base_data_id,
        base_rows_sha256=base_rows_hash,
        file=f"overlay-{digest[:16]}.json.gz",
        sha256=digest,
        # 作った本体が、読む側の検査を通ることも確かめる
        rows=len(parse_overlay(body, today=now.date()).rows),
    )

    # ⑤ 前の版
    kept = _kept_previous_versions(previous_dir, published_data_id, new_version)
    versions = [new_version, *(version for version, _ in kept)]
    try:
        manifest = build_overlay_manifest(versions)
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / new_version.file).write_bytes(body)
        for version, previous_body in kept:
            (out_dir / version.file).write_bytes(previous_body)
        (out_dir / MANIFEST_NAME).write_bytes(manifest)
    except (OverlayError, OSError) as exc:
        print(f"上書きを書けません: {exc}", file=sys.stderr)
        return 1
    print(
        f"上書き {new_version.rows} 行（基準の取引日 {new_version.trade_date}・"
        f"base_data_id {base_data_id}・版 {len(versions)} 件）を {out_dir} に書きました"
    )
    return 0
