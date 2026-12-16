"""FSDS キャッシュのメタデータ（計画 B-3 の Task 3・D1）。

⚠ 索引を1本にせず、四半期ごとに JSON を持つ（計画 D1）。
索引1本だと1四半期の更新のたびに全体を書き直すことになり、
原子的 rename が他の四半期の記録まで巻き込む。

記録する5項目は設計 13-2節が定める:
URL / 取得日時 / SHA-256 / バイト数 / 展開と解析の成否。
"""

import json
import os
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from src.market.fsds.quarter import Quarter


@dataclass(frozen=True)
class CacheRecord:
    """1四半期ぶんのキャッシュの記録。⚠ 日時は naive UTC。"""

    quarter: Quarter
    url: str
    fetched_at: datetime
    sha256: str
    size_bytes: int
    check_ok: bool
    check_detail: str

    def __post_init__(self) -> None:
        # naive UTC を入口で守る（`AdoptedFact.acceptance` と同じ扱い）。
        # aware を混ぜると比較が TypeError になるか、暗黙のローカル解釈で順序が狂う
        if self.fetched_at.tzinfo is not None:
            raise ValueError("fetched_at は naive UTC にしてください")
        # ⚠ sha256 の形を入口で守る。`quarter` と `fetched_at` は
        # `Quarter.parse` / `datetime.fromisoformat` が型ごと弾くが、
        # `sha256` は素通りしてしまう。
        # ⚠ 壊れた sha を基準として読めてしまうと、次の取得で必ず不一致になり、
        # 2回取得して一致 → **隔離**へ落ちる。つまり「上流が改訂した」という
        # 誤った結論を生み、審査待ちの列に偽の候補が積まれる（設計 13-2節の手順6）。
        # 正しい回復は「記録が読めない → 初回扱いで基準を作り直す」（同 手順0）。
        if len(self.sha256) != 64 or not all(
            c in "0123456789abcdef" for c in self.sha256
        ):
            raise ValueError(f"sha256 は小文字 hex 64桁にしてください: {self.sha256!r}")
        if self.size_bytes < 0:
            raise ValueError(f"size_bytes が負です: {self.size_bytes}")


def record_path(cache_dir: Path, quarter: Quarter) -> Path:
    return cache_dir / f"{quarter}.json"


def history_path(cache_dir: Path, quarter: Quarter) -> Path:
    """基準が差し替わった履歴（1行1記録の JSONL）。

    ⚠ 承認で基準を差し替えると、旧基準の SHA が記録から消える。
    設計 13-2節は「書き換えてしまうと、改訂が起きた事実そのものが消える」ことを
    避けよと定めているので、差し替える前の記録をここへ残す（裁定 D15）。
    """
    return cache_dir / f"{quarter}.history.jsonl"


def _to_payload(record: CacheRecord) -> dict[str, object]:
    """記録を JSON へ落とす形にする。⚠ `write_record` と `append_history` で同じ形。"""
    return {
        "quarter": str(record.quarter),
        "url": record.url,
        "fetched_at": record.fetched_at.isoformat(),
        "sha256": record.sha256,
        "size_bytes": record.size_bytes,
        "check_ok": record.check_ok,
        "check_detail": record.check_detail,
    }


def _from_payload(raw: object) -> CacheRecord | None:
    """JSON から復元する。読めなければ `None`（例外にしない）。"""
    if not isinstance(raw, dict):
        return None
    try:
        return CacheRecord(
            quarter=Quarter.parse(raw["quarter"]),
            url=raw["url"],
            fetched_at=datetime.fromisoformat(raw["fetched_at"]),
            sha256=raw["sha256"],
            size_bytes=raw["size_bytes"],
            check_ok=raw["check_ok"],
            check_detail=raw["check_detail"],
        )
    except (KeyError, TypeError, ValueError):
        return None


def write_record(path: Path, record: CacheRecord) -> None:
    """原子的に書く（一時ファイル → replace。`submissions_import._write_atomic` と同じ作法）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = _to_payload(record)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def read_record(path: Path) -> CacheRecord | None:
    """読めない・壊れている・項目が欠けていれば `None`。

    ⚠ 例外にしない。記録が読めないなら「基準が無い」として初回扱いへ落とす
    （設計 13-2節の手順0）。推測で埋めない。
    """
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return _from_payload(raw)


def append_history(path: Path, record: CacheRecord) -> None:
    """履歴へ1行追記する。

    ⚠ **`write_record` の原子的 rename を使わない。** 追記は「既存の中身を保ったまま
    末尾へ足す」操作で、rename で置き換えると過去の行ごと入れ替わる。
    ⚠ **1記録＝1行にする**（`indent` を付けない）。行が分かれると、途中で落ちたときに
    どこまでが1件か分からなくなる。
    ⚠ 途中で落ちて行が欠けることはありうる。**その行は `read_history` が飛ばす。**
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(_to_payload(record), ensure_ascii=False) + "\n"
    with open(path, "a", encoding="utf-8") as f:
        f.write(line)


def read_history(path: Path) -> list[CacheRecord]:
    """履歴を古い順に返す。ファイルが無ければ空。

    ⚠ **読めない行は飛ばす**（例外にしない）。追記の途中で落ちた行や、
    将来 payload の形が変わった行が混ざっても、読める分は返す。
    ⚠ `read_record` が「読めない記録を初回扱いへ落とす」のと同じ方針。
    """
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    records: list[CacheRecord] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
        except json.JSONDecodeError:
            continue
        record = _from_payload(raw)
        if record is not None:
            records.append(record)
    return records
