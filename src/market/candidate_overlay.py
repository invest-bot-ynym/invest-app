"""候補の一式（置き場③の形式 5）の形・検査・読み書き（作り直し② C 部 Task 5）。

毎日の処理（Actions）が候補を判定し（`candidate_run`）、一式と一覧（`manifest.json`）を作って
private の置き場③へ置く。置き場③に置く版は 1 つだけ。

⚠ 一式に入れるのは、銘柄・CIK・枠・状態・並べる値・条件ごとの結果・株価の位置（丸めた整数）と、
市場の数字（丸めた整数。設計 28 章）と、値段の高さ（日の割合の整数。設計 30 章）だけ。
終値・日足と、丸めていない比率は置かない（置くのは元の株価に戻せない値だけ、と決めている。行の欄は完全一致で確かめる）。
PER も置かない（1 株利益は公開の数字なので、掛けると株価に戻る）。
⚠ ブラウザの中の Python も読むので、先頭の import は標準ライブラリと `src.analysis` だけ。
判定側と SQLAlchemy は、使う関数の中で読む。
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import re
import sys
import zlib
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, fields
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from src.analysis.candidates import (
    CANDIDATES_VERSION,
    NOT_OVEREXTENDED,
    CandidateState,
    PricePosition,
    candidate_state,
)
from src.analysis.followup import Group
from src.analysis.judgement import RANK_LIMIT, Check, Verdict
from src.analysis.market_figures import (
    MIN_BREADTH_STOCKS,
    SECTOR_SYMBOLS,
    Breadth,
    IndexPosition,
    MarketFigures,
    SectorStrength,
)
from src.analysis.segments import Segment

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

OVERLAY_FORMAT = 5
# 読める形式。前の形は、配った後、次の毎日の処理が作り直すまで置き場③と端末に残る（2 は株価の位置が無く、
# 3 は市場の数字が無く、4 は値段の高さが無い）
_READABLE_FORMATS = frozenset({2, 3, 4, OVERLAY_FORMAT})
MANIFEST_NAME = "manifest.json"
GUIDES_NAME = "guides.json"
MAX_OVERLAY_ROWS = 2000
MAX_VALUATION_ROWS = 300
# 解いた後の大きさの上限（圧縮爆弾を避ける）
MAX_OVERLAY_BYTES = 8 * 1024 * 1024
MAX_CIK = 9_999_999_999
# 最新の足が使えない行に足す条件の鍵（値は unknown だけ）
PRICE_CHECK = "price"
# 価格取得の候補のうち fetch_failed を許す割合の上限（5%）
_MAX_FAILED_PERCENT = 5

_CHECK_KEYS = {
    Segment.ROTATION.value: frozenset({"quality", "growth", "strength", NOT_OVEREXTENDED}),
    Segment.MULTIBAGGER.value: frozenset({"fcf", "shares", "gap", "revenue"}),
}
_VERDICTS = frozenset(verdict.value for verdict in Verdict)
_ROW_KEYS = frozenset({"symbol", "cik", "segment", "state", "rank_value", "checks"})
# 株価の位置の欄と、値の範囲（`PricePosition` の欄と同じ名前）
_POSITION_RANGES = {"from_high": (-100, 0), "from_low": (0, RANK_LIMIT), "daily_move": (0, RANK_LIMIT)}
_BODY_KEYS = frozenset(
    {"format", "base_data_id", "trade_date", "fetched_at", "rules_version", "materials_version", "rows"}
)
_MARKET_KEYS = frozenset({"week_date", "index", "breadth", "sectors"})
_PERCENT_FIELDS = tuple(field.name for field in fields(Breadth) if field.name != "stocks")
_SPAN_FIELDS = tuple(field.name for field in fields(SectorStrength) if field.name != "symbol")
_MANIFEST_KEYS = frozenset(
    {"format", "trade_date", "fetched_at", "base_data_id", "file", "sha256", "rows"}
)
_SYMBOL_RE = re.compile(r"[A-Z0-9.\-$]{1,12}")
_VERSION_RE = re.compile(r"[a-z0-9-]{1,40}")
_DATA_ID_RE = re.compile(r"[0-9a-f]{16}")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_FILE_RE = re.compile(r"overlay-[0-9a-f]{16}\.json\.gz")
_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_DATETIME_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}")


class OverlayError(ValueError):
    """候補の一式・その一覧が、決めた形・範囲に合わない。"""


class OverlayFormatError(OverlayError):
    """形式の番号が違う（端末が「前の形」を見分けるため）。"""


@dataclass(frozen=True)
class CandidateRow:
    symbol: str
    cik: int
    segment: str  # rotation・multibagger
    state: str  # qualified・overextended・unknown
    rank_value: int | None
    checks: Mapping[str, str]  # 条件の鍵 → met・unmet・unknown
    position: PricePosition = PricePosition()


@dataclass(frozen=True)
class ValuationRow:
    """値段の高さ。`share` は、この 3 年のうち PER が取引日より低かった日の割合（1 が 1%）。"""

    symbol: str
    cik: int
    share: int


@dataclass(frozen=True)
class CandidateSet:
    trade_date: date
    rows: tuple[CandidateRow, ...]
    market: MarketFigures | None = None
    valuation: tuple[ValuationRow, ...] = ()
    # rotation の銘柄 → 答え合わせの組（`top` と `all` のほか）。一式には書かず、控えだけが使う
    extras: Mapping[str, frozenset[Group]] = field(default_factory=dict)


@dataclass(frozen=True)
class Overlay:
    """検査を通った一式。"""

    base_data_id: str
    trade_date: date
    fetched_at: datetime
    rules_version: str
    materials_version: str
    rows: tuple[CandidateRow, ...]
    market: MarketFigures | None = None
    valuation: tuple[ValuationRow, ...] | None = None  # None は、値段の高さの無い前の形式


@dataclass(frozen=True)
class OverlayManifest:
    """置き場③の `manifest.json`。`file` は `overlay-<16 桁の 16 進>.json.gz`。"""

    trade_date: date
    fetched_at: datetime
    base_data_id: str
    file: str
    sha256: str
    rows: int


# ---------------------------------------------------------------------------
# 値の検査と JSON の読み書き
# ---------------------------------------------------------------------------


def checked_int(value: object, low: int, high: int, name: str) -> int:
    """`low` 以上 `high` 以下の整数（bool・小数・文字列は通さない）。"""
    if not isinstance(value, int) or type(value) is not int or not low <= value <= high:
        raise OverlayError(f"{name} が {low}〜{high} の整数でない")
    return value


def _checked_text(value: object, pattern: re.Pattern[str], name: str) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise OverlayError(f"{name} の形が違う")
    return value


def checked_date(value: object, name: str) -> date:
    text = _checked_text(value, _DATE_RE, name)
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise OverlayError(f"{name} が存在しない日付") from None


def checked_symbol(value: object) -> str:
    return _checked_text(value, _SYMBOL_RE, "symbol")


def checked_version(value: object, name: str) -> str:
    return _checked_text(value, _VERSION_RE, name)


def _parse_datetime(value: object, name: str) -> datetime:
    """時差なし（UTC）の `YYYY-MM-DDTHH:MM:SS`。"""
    text = _checked_text(value, _DATETIME_RE, name)
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        raise OverlayError(f"{name} が存在しない日時") from None


def _format_datetime(value: datetime) -> str:
    if value.tzinfo is not None:
        raise OverlayError("日時は時差なし（naive UTC）で渡す")
    return value.isoformat(timespec="seconds")


def _no_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise OverlayError("JSON のキーが重複している")
        result[key] = value
    return result


def _reject_constant(name: str) -> object:
    raise OverlayError("JSON に NaN・Infinity は使えない")


def loads(raw: bytes, what: str) -> object:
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


def _checked_object(body: object, keys: frozenset[str], what: str) -> dict[str, object]:
    """形式の番号を先に見てから、欄の集合を確かめる。

    一式の `market`（市場の数字）は形式 4 から、`valuation`（値段の高さ）は形式 5 から。
    """
    if not isinstance(body, dict):
        raise OverlayError(f"{what}が JSON のオブジェクトでない")
    found = body.get("format")
    if type(found) is not int or found not in _READABLE_FORMATS:
        raise OverlayFormatError(f"{what}の format が読める番号でない")
    if keys is _BODY_KEYS:
        added = (("market", 4), ("valuation", 5))
        keys = keys | {key for key, since in added if found >= since}
    if set(body) != keys:
        raise OverlayError(f"{what}の欄が決めた形と違う")
    return body


def canonical(obj: object) -> bytes:
    """正規の JSON（キーを並べ・空白なし・NaN なし）。"""
    return json.dumps(
        obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def as_bytes(data: object, what: str) -> bytes:
    """バイト列を `bytes` にする。ブラウザ（Pyodide）の `to_py()` は memoryview を返す。"""
    if not isinstance(data, bytes | bytearray | memoryview):
        raise OverlayError(f"{what}がバイト列でない")
    return bytes(data)


def decompress(data: bytes | bytearray | memoryview, what: str) -> bytes:
    raw_bytes = as_bytes(data, what)
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(raw_bytes)) as stream:
            raw = stream.read(MAX_OVERLAY_BYTES + 1)
    except (OSError, EOFError, zlib.error):
        raise OverlayError(f"{what}が gzip として読めない") from None
    if len(raw) > MAX_OVERLAY_BYTES:
        raise OverlayError(f"{what}を解いた後が {MAX_OVERLAY_BYTES} バイトを超える")
    return raw


# ---------------------------------------------------------------------------
# 一式
# ---------------------------------------------------------------------------


def _checked_position(raw: Mapping[str, object]) -> PricePosition:
    return PricePosition(
        **{
            name: None if raw[name] is None else checked_int(raw[name], low, high, name)
            for name, (low, high) in _POSITION_RANGES.items()
        }
    )


def _checked_row(raw: object, *, has_position: bool) -> CandidateRow:
    keys = _ROW_KEYS | _POSITION_RANGES.keys() if has_position else _ROW_KEYS
    if not isinstance(raw, dict) or set(raw) != keys:
        raise OverlayError("行の欄が決めた形と違う")
    symbol = _checked_text(raw["symbol"], _SYMBOL_RE, "symbol")
    cik = checked_int(raw["cik"], 1, MAX_CIK, "cik")
    segment = raw["segment"]
    if not isinstance(segment, str) or segment not in _CHECK_KEYS:
        raise OverlayError("segment が知らない枠の名前")
    checks = raw["checks"]
    if not isinstance(checks, dict) or set(checks) - {PRICE_CHECK} != _CHECK_KEYS[segment]:
        raise OverlayError("checks の鍵が、枠の条件と違う")
    if not all(isinstance(value, str) and value in _VERDICTS for value in checks.values()):
        raise OverlayError("checks の値が met・unmet・unknown でない")
    if checks.get(PRICE_CHECK, Verdict.UNKNOWN) != Verdict.UNKNOWN:
        raise OverlayError(f"checks の {PRICE_CHECK} は unknown だけ")
    state = raw["state"]
    derived = candidate_state({key: Check(Verdict(value)) for key, value in checks.items()})
    # 見送り（rejected）の行は一式に入れない
    if derived is CandidateState.REJECTED or state != derived.value:
        raise OverlayError("state が checks から出る状態と違う")
    rank_value = raw["rank_value"]
    if rank_value is not None:
        rank_value = checked_int(rank_value, -RANK_LIMIT, RANK_LIMIT, "rank_value")
    elif derived is not CandidateState.UNKNOWN:
        raise OverlayError("rank_value が null でよいのは unknown の行だけ")
    position = _checked_position(raw) if has_position else PricePosition()
    return CandidateRow(symbol, cik, segment, derived.value, rank_value, dict(checks), position)


def checked_fields(raw: object, keys: frozenset[str], name: str) -> dict[str, object]:
    if not isinstance(raw, dict) or set(raw) != keys:
        raise OverlayError(f"{name} の欄が決めた形と違う")
    return raw


def _checked_market(raw: object, trade_date: date) -> MarketFigures | None:
    if raw is None:
        return None
    body = checked_fields(raw, _MARKET_KEYS, "market")
    week_date = checked_date(body["week_date"], "week_date")
    if week_date >= trade_date:
        raise OverlayError("week_date が trade_date より前でない")
    index = None
    if body["index"] is not None:
        found = checked_fields(body["index"], frozenset({"now", "week"}), "index")
        index = IndexPosition(
            checked_int(found["now"], -1000, RANK_LIMIT, "now"),
            checked_int(found["week"], -1000, RANK_LIMIT, "week"),
        )
    spread = None
    if body["breadth"] is not None:
        found = checked_fields(body["breadth"], frozenset({"stocks", *_PERCENT_FIELDS}), "breadth")
        spread = Breadth(
            stocks=checked_int(found["stocks"], MIN_BREADTH_STOCKS, MAX_OVERLAY_ROWS, "stocks"),
            **{name: checked_int(found[name], 0, 100, name) for name in _PERCENT_FIELDS},
        )
    raw_sectors = body["sectors"]
    if not isinstance(raw_sectors, list):
        raise OverlayError("sectors が配列でない")
    sectors = []
    for item in raw_sectors:
        found = checked_fields(item, frozenset({"symbol", *_SPAN_FIELDS}), "sectors")
        values = {
            name: None
            if found[name] is None
            else checked_int(found[name], -RANK_LIMIT, RANK_LIMIT, name)
            for name in _SPAN_FIELDS
        }
        sectors.append(SectorStrength(_checked_text(found["symbol"], _SYMBOL_RE, "symbol"), **values))
    if tuple(item.symbol for item in sectors) != SECTOR_SYMBOLS:
        raise OverlayError("sectors の並びが、決めた業種と違う")
    return MarketFigures(week_date, index, spread, tuple(sectors))


def _market_body(market: MarketFigures | None) -> dict[str, object] | None:
    if market is None:
        return None
    return {**asdict(market), "week_date": market.week_date.isoformat()}


def _checked_valuation(raw: object) -> tuple[ValuationRow, ...]:
    """`[[銘柄, CIK, 割合], …]`。銘柄の順で、同じ銘柄は 1 回だけ。"""
    if not isinstance(raw, list) or len(raw) > MAX_VALUATION_ROWS:
        raise OverlayError(f"valuation が {MAX_VALUATION_ROWS} 行までの配列でない")
    rows = []
    for item in raw:
        if not isinstance(item, list) or len(item) != 3:
            raise OverlayError("valuation の行が、銘柄・CIK・割合の 3 つでない")
        rows.append(
            ValuationRow(
                _checked_text(item[0], _SYMBOL_RE, "symbol"),
                checked_int(item[1], 1, MAX_CIK, "cik"),
                checked_int(item[2], 0, 100, "share"),
            )
        )
    symbols = [row.symbol for row in rows]
    if symbols != sorted(set(symbols)):
        raise OverlayError("valuation が銘柄の順でないか、同じ銘柄が 2 回ある")
    return tuple(rows)


def parse_overlay(data: bytes | bytearray | memoryview, *, today: date | None = None) -> Overlay:
    """一式を検査して読む。外れたら `OverlayError`。

    `today` は「未来の取引日」を弾く基準（既定は UTC の今日。試験で差し替える）。
    `rules_version` が今のコードと違っても、形が合えば読む（比べるかは画面が決める）。
    """
    body = _checked_object(loads(decompress(data, "候補の一式"), "候補の一式"), _BODY_KEYS, "候補の一式")
    base_data_id = _checked_text(body["base_data_id"], _DATA_ID_RE, "base_data_id")
    trade_date = checked_date(body["trade_date"], "trade_date")
    if trade_date > (today if today is not None else datetime.now(UTC).date()):
        raise OverlayError("trade_date が未来")
    fetched_at = _parse_datetime(body["fetched_at"], "fetched_at")
    rules_version = _checked_text(body["rules_version"], _VERSION_RE, "rules_version")
    materials_version = _checked_text(body["materials_version"], _VERSION_RE, "materials_version")
    raw_rows = body["rows"]
    if not isinstance(raw_rows, list):
        raise OverlayError("rows が配列でない")
    if len(raw_rows) > MAX_OVERLAY_ROWS:
        raise OverlayError(f"rows が上限（{MAX_OVERLAY_ROWS}）を超える")
    has_position = body["format"] != 2
    rows = tuple(_checked_row(raw, has_position=has_position) for raw in raw_rows)
    if len({(row.segment, row.symbol) for row in rows}) != len(rows):
        raise OverlayError("同じ枠の同じ銘柄が 2 回ある")
    market = _checked_market(body.get("market"), trade_date)
    valuation = _checked_valuation(body["valuation"]) if "valuation" in body else None
    return Overlay(
        base_data_id,
        trade_date,
        fetched_at,
        rules_version,
        materials_version,
        rows,
        market,
        valuation,
    )


def build_overlay(candidates: CandidateSet, *, base_data_id: str, fetched_at: datetime) -> bytes:
    """一式の本体。正規の JSON を `gzip(mtime=0)` にする（同じ入力から同じ値）。"""
    from src.market.company_materials import MATERIALS_VERSION

    body = {
        "format": OVERLAY_FORMAT,
        "base_data_id": base_data_id,
        "trade_date": candidates.trade_date.isoformat(),
        "fetched_at": _format_datetime(fetched_at),
        "rules_version": CANDIDATES_VERSION,
        "materials_version": MATERIALS_VERSION,
        "rows": [
            {
                "symbol": row.symbol,
                "cik": row.cik,
                "segment": row.segment,
                "state": row.state,
                "rank_value": row.rank_value,
                "checks": dict(row.checks),
                **asdict(row.position),
            }
            for row in candidates.rows
        ],
        "market": _market_body(candidates.market),
        "valuation": [
            [row.symbol, row.cik, row.share]
            for row in sorted(candidates.valuation, key=lambda row: row.symbol)
        ],
    }
    data = gzip.compress(canonical(body), compresslevel=9, mtime=0)
    # 作った本体が、読む側の検査を通ることを確かめる（取った日より後の取引日は無い）
    parse_overlay(data, today=fetched_at.date())
    return data


# ---------------------------------------------------------------------------
# 一覧（置き場③の manifest.json）
# ---------------------------------------------------------------------------


def build_manifest(manifest: OverlayManifest) -> bytes:
    data = canonical(
        {
            "format": OVERLAY_FORMAT,
            "trade_date": manifest.trade_date.isoformat(),
            "fetched_at": _format_datetime(manifest.fetched_at),
            "base_data_id": manifest.base_data_id,
            "file": manifest.file,
            "sha256": manifest.sha256,
            "rows": manifest.rows,
        }
    )
    parse_manifest(data)  # 作った一覧が、読む側の検査を通ることを確かめる
    return data


def parse_manifest(data: bytes | bytearray | memoryview) -> OverlayManifest:
    """置き場③の `manifest.json` を検査して読む。外れたら `OverlayError`。"""
    what = "候補の一式の一覧"
    body = _checked_object(loads(as_bytes(data, what), what), _MANIFEST_KEYS, what)
    return OverlayManifest(
        trade_date=checked_date(body["trade_date"], "trade_date"),
        fetched_at=_parse_datetime(body["fetched_at"], "fetched_at"),
        base_data_id=_checked_text(body["base_data_id"], _DATA_ID_RE, "base_data_id"),
        file=_checked_text(body["file"], _FILE_RE, "file"),
        sha256=_checked_text(body["sha256"], _SHA256_RE, "sha256"),
        rows=checked_int(body["rows"], 0, MAX_OVERLAY_ROWS, "rows"),
    )


# ---------------------------------------------------------------------------
# candidates（Actions が毎日流す入口）
# ---------------------------------------------------------------------------


def _read_base_data_id(path: Path) -> str:
    """公開データの `manifest.json` から `data_id` を読む。"""
    try:
        body = loads(path.read_bytes(), "公開データの manifest")
    except OSError:
        raise OverlayError("公開データの manifest を読めない") from None
    if not isinstance(body, dict):
        raise OverlayError("公開データの manifest が JSON のオブジェクトでない")
    return _checked_text(body.get("data_id"), _DATA_ID_RE, "data_id")


def _carry_guides(previous_dir: Path | None, out_dir: Path) -> None:
    """前の置き場③の `guides.json` を、検査してから写す。壊れていれば写さない（処理は止めない）。"""
    if previous_dir is None or not (previous_dir / GUIDES_NAME).exists():
        return
    from src.market.guide_numbers import guides_bytes, parse_guides

    try:
        guides = parse_guides((previous_dir / GUIDES_NAME).read_bytes())
        (out_dir / GUIDES_NAME).write_bytes(guides_bytes(guides))
    except (OSError, ValueError) as exc:  # GuidesError を含む
        print(f"警告: 前の {GUIDES_NAME} を写せません: {exc}", file=sys.stderr)


def run_candidates(
    session: Session,
    *,
    out_dir: Path,
    base_manifest: Path,
    previous_dir: Path | None,
    now: datetime,
) -> int:
    """候補を判定し、一式と一覧を `out_dir` に書く。終了コードを返す（DB には書かない）。

    次のどれかなら何も書かずに 1: 公開データの manifest が読めない・最新の価格 run が使えない・
    判定の日が、足が確定しているはずの最新の取引日と違う・取りに行った候補の fetch_failed が
    5% を超える。⚠ 株価・候補の中身はログに出さない（件数と日付だけ）。
    """
    from src.market.candidate_followup import write_followup
    from src.market.candidate_run import failed_candidates, judge_candidates
    from src.market.us_market_calendar import expected_bar_date

    try:
        base_data_id = _read_base_data_id(base_manifest)
        candidates = judge_candidates(session)
        expected = expected_bar_date(now)
        if candidates.trade_date != expected:
            print(
                f"価格 run の基準の取引日（{candidates.trade_date}）が、"
                f"足が確定しているはずの最新の取引日（{expected}）と違います",
                file=sys.stderr,
            )
            return 1
        failed, total = failed_candidates(session)
        if failed * 100 > _MAX_FAILED_PERCENT * total:
            print(
                f"取りに行った候補 {total} 件のうち fetch_failed が {failed} 件で、"
                f"{_MAX_FAILED_PERCENT}% を超えています",
                file=sys.stderr,
            )
            return 1
        fetched_at = now.replace(microsecond=0)
        body = build_overlay(candidates, base_data_id=base_data_id, fetched_at=fetched_at)
        digest = hashlib.sha256(body).hexdigest()
        manifest = OverlayManifest(
            trade_date=candidates.trade_date,
            fetched_at=fetched_at,
            base_data_id=base_data_id,
            file=f"overlay-{digest[:16]}.json.gz",
            sha256=digest,
            rows=len(candidates.rows),
        )
        manifest_bytes = build_manifest(manifest)
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / manifest.file).write_bytes(body)
        (out_dir / MANIFEST_NAME).write_bytes(manifest_bytes)
    except (OSError, ValueError) as exc:  # OverlayError を含む
        print(f"候補の一式を作れません: {exc}", file=sys.stderr)
        return 1
    _carry_guides(previous_dir, out_dir)
    write_followup(session, candidates, previous_dir=previous_dir, out_dir=out_dir)
    print(
        f"候補の一式 {manifest.rows} 行・値段の高さ {len(candidates.valuation)} 社"
        f"（基準の取引日 {manifest.trade_date}・base_data_id {base_data_id}）を {out_dir} に書きました"
    )
    return 0
