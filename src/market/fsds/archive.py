"""FSDS の zip の検査と要約（計画 B-3 の Task 2・D5）。

⚠ ここで確かめるのは3つだけ（計画 D5）:
①zip として開ける ②`sub.txt` と `num.txt` が在る ③それぞれのヘッダが読めて空でない。
⚠ **全行の解析は B-4 の担当。**600MB × 12 を取得のたびに読むと、
取り込み本体と同じ仕事を2回することになる。
⚠ 一方で「zip が開けるか」すら見ないと、壊れたファイルを基準として記録してしまう
（設計 13-2節「壊れたキャッシュを正規として扱うと、再実行しても復旧できない」）。
"""

import hashlib
import zipfile
from dataclasses import dataclass
from pathlib import Path

#: zip の中で使うメンバー（設計 3節。残り3つは使わない）
REQUIRED_MEMBERS = ("sub.txt", "num.txt")

_CHUNK = 1024 * 1024


def sha256_of(path: Path) -> str:
    """ファイルの SHA-256（小文字 hex 64桁）。

    ⚠ 全体をメモリに載せない（zip は 60〜128MB）。
    """
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass(frozen=True)
class ArchiveCheck:
    """zip の検査結果。`detail` は記録へそのまま残す（後から理由を追えるように）。"""

    ok: bool
    detail: str


def check_archive(path: Path) -> ArchiveCheck:
    """計画 D5 の3点を確かめる。⚠ 例外を投げず、結果を値で返す。"""
    try:
        with zipfile.ZipFile(path) as zf:
            names = set(zf.namelist())
            missing = [m for m in REQUIRED_MEMBERS if m not in names]
            if missing:
                return ArchiveCheck(False, f"メンバーが欠けています: {', '.join(missing)}")
            for member in REQUIRED_MEMBERS:
                with zf.open(member) as f:
                    header = f.readline()
                if not header.strip():
                    return ArchiveCheck(False, f"{member} のヘッダが空です")
    except zipfile.BadZipFile as exc:
        return ArchiveCheck(False, f"zip として開けません: {exc}")
    except OSError as exc:
        return ArchiveCheck(False, f"読み出しに失敗しました: {exc}")
    return ArchiveCheck(True, "zip を開き、sub.txt と num.txt のヘッダを確認（全行は未検査）")
