"""公開データ（置き場①の `data/`）の名前と分け方（P3 Task 4。判断 16・17）。

公開データは、core（`core.db.gz`）と、CIK で分けた facts（`facts-NN.db.gz`）の 64 個の
SQLite を gzip したもの。`data/manifest.json` が今の版（`data_id`）とファイルの sha256 を持つ。

⚠ このモジュールはブラウザの中の Python も読む（`tools/build_data` の切り出しと、ブラウザの
facts の読み込みが、同じ分け方・同じ `data_id` の決め方を使う）。標準ライブラリだけを import する。
"""

import hashlib
from collections.abc import Mapping

FACTS_PARTS = 64
CORE_FILE = "core.db.gz"
MANIFEST_FILE = "manifest.json"
DATA_ID_LENGTH = 16


def facts_part(cik: int, parts: int = FACTS_PARTS) -> int:
    """CIK が入る分割の番号。CIK の 10 進の文字列の sha256 の先頭 4 バイトを `parts` で割った余り。

    P0 の切り出し（`tools/browser_p0/sizes.py`）と同じ分け方。
    """
    digest = hashlib.sha256(str(int(cik)).encode("ascii")).digest()
    return int.from_bytes(digest[:4], "big") % parts


def facts_file_name(part: int) -> str:
    """分割 `part` のファイル名（`facts-00.db.gz` 〜 `facts-63.db.gz`）。"""
    if not 0 <= part < FACTS_PARTS:
        raise ValueError(f"分割の番号が範囲外: {part}")
    return f"facts-{part:02d}.db.gz"


def compute_data_id(sha256_by_name: Mapping[str, str]) -> str:
    """ファイル名と sha256 の一覧（名前の順）の sha256 の先頭 16 桁。

    1 行が `<名前> <sha256>\\n`。ファイルの中身が同じなら同じ値になる。
    """
    text = "".join(f"{name} {sha256_by_name[name]}\n" for name in sorted(sha256_by_name))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:DATA_ID_LENGTH]
