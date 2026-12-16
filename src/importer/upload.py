"""配当 CSV のアップロードの受け付け（クラウド配置 設計 5章）。

検証（名前・大きさ）と保存先の決定だけを持つ純粋な部品。HTTP・DB・取り込み本体には
触れない（取り込みは既存の `run_import` が取込フォルダを走査して行う）。
"""

from datetime import datetime
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath, PureWindowsPath

from src.importer.service import FILE_PATTERN

MAX_UPLOAD_BYTES = 5 * 1024 * 1024  # SBI の配当 CSV は数十 KB。桁違いのものは受け付けない

EMPTY_NAME_TEXT = "ファイル名が空です"  # ルートが名前の無いファイルを断る理由に使う
UNNAMED_LABEL = "(名前なし)"  # 名前の無いファイルを結果の一覧に出すときの表示名
_NAME_RULE_TEXT = f"{FILE_PATTERN} の名前のファイルだけ受け付けます"
_TOO_LARGE_TEXT = "5MB を超えるファイルは受け付けません"


_FORBIDDEN_CHARS = frozenset(':*?"<>|')


def safe_name(filename: str | None) -> str | None:
    """ブラウザが送った名前から、ディレクトリ部分を落とした名前だけを返す。

    `/` と `\\` の両方を区切りとして扱う（送り手の OS によって混ざる）。
    末尾が区切りで終わる名前（ファイル名の部分が無い）と、名前が残らない場合は None。
    制御文字と `: * ? " < > |` を含む名前も None（Windows の PC では `:` が代替データストリームへの
    書き込みになり、`?` などは OSError で 500 になるため）。
    """
    if not filename or filename.endswith(("/", "\\")):
        return None
    name = PureWindowsPath(PurePosixPath(filename).name).name
    if any(ord(c) < 0x20 or c == "\x7f" or c in _FORBIDDEN_CHARS for c in name):
        return None
    return name or None


def upload_error(filename: str | None, size: int) -> str | None:
    """受け付けられないときの理由（画面に出す固定文言）。受け付けるなら None。

    名前は `FILE_PATTERN` と大文字小文字を区別して照合する（Linux では glob も区別するので、
    ここで通したものが取り込みで拾われない事故を防ぐ）。
    """
    name = safe_name(filename)
    if name is None:
        return EMPTY_NAME_TEXT
    if not fnmatchcase(name, FILE_PATTERN):
        return _NAME_RULE_TEXT
    if size > MAX_UPLOAD_BYTES:
        return _TOO_LARGE_TEXT
    return None


def unique_target(directory: Path, name: str, now: datetime) -> Path:
    """保存先。同名があれば上書きせず `_YYYYMMDD-HHMMSS` を付け、それも在れば `-2`, `-3` …。

    別名にしても接頭辞 `DISTRIBUTION_` と拡張子 `.csv` は保つ（取り込みの走査に合うように）。
    """
    target = directory / name
    if not target.exists():
        return target
    stem, suffix = name[: -len(".csv")], ".csv"
    stamp = now.strftime("%Y%m%d-%H%M%S")
    candidate = directory / f"{stem}_{stamp}{suffix}"
    n = 2
    while candidate.exists():
        candidate = directory / f"{stem}_{stamp}-{n}{suffix}"
        n += 1
    return candidate
