"""前回窓の記録（設計 2026-09-19-db-swap-design.md 6章「前回窓の記録（項目9）」）。

⚠ **読み方は fail-closed。** 記録が無ければ「窓の履歴がまだ無い」として `None` を返すが、
記録はあるのに壊れている（JSON として読めない・`phase` が無い・未知の値）ときは
**推定で埋めず** `WindowRecordError` にする。初回か2回目以降かの判定を誤ると
B-4a／B-4b どちらの受入条件で差し替えるかを取り違えるため。

⚠ **書き方は追記のみ**（既存行を書き換えない）。1行＝1相を `flush()` → `os.fsync()` まで
行ってから返す（「第1相〔pending〕を耐久化してから差し替えへ進む」設計上の要求）。
"""

import json
import os
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from src.storage.promotion import promotion_hash16


class WindowPhase(StrEnum):
    """窓記録の1行が示す相。"""

    PENDING = "pending"
    COMMITTED = "committed"
    ROLLED_BACK = "rolled-back"


class WindowRecordError(Exception):
    """窓記録が壊れていて、推定で埋められない。"""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def window_record_path(prod_db: Path) -> Path:
    """本番 DB の実パスから窓記録のパスを導く。

    ⚠ hash16 はロック（`promotion.lock_path_for_db`）と同じ導出を共有する
    （`promotion_hash16`）。昇格先と1対1にするための指紋。
    """
    resolved = prod_db.resolve()
    return resolved.parent / f"promotion_window-{promotion_hash16(resolved)}.jsonl"


def append_phase(path: Path, entry: dict[str, object]) -> None:
    """1行 JSON を追記する（既存行は書き換えない）。

    ⚠ `entry["phase"]` が `WindowPhase` の値であることを検証してから書く。
    ここで検証を落とすと、未知の値が耐久化されてしまい、以後の `read_last` が
    永久に `WindowRecordError` を返す（自己修復できない）。
    """
    phase = entry.get("phase")
    if phase not in {p.value for p in WindowPhase}:
        raise WindowRecordError(f"未知の phase は追記できません: {phase!r}")
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n"
    with open(path, "a", encoding="utf-8") as f:
        f.write(line)
        f.flush()
        os.fsync(f.fileno())


@dataclass(frozen=True)
class PreviousWindow:
    """前回窓（B-4b 計画 F3 の表で決めた、比較の相手になる committed 行）。"""

    entry: dict[str, object]  # 採用した committed 行そのもの
    window: tuple[str, ...]  # entry["window"]（ソート済み）
    after_rollback: bool  # 最後の行が rolled-back だったか


def read_last(path: Path) -> dict[str, object] | None:
    """最後の行（＝最新の相）を返す。ファイルが無ければ `None`。

    ⚠ **全行を検証する。** 最後の行だけでなく途中の行も壊れていれば
    `WindowRecordError`（推定で埋めない＝fail-closed）。空行は無視する。
    ⚠ **`None` を返すのはファイルが存在しないときだけ。** 権限・I/O エラー・
    UTF-8 として読めない等は `WindowRecordError`（「読めない」を「記録なし」＝初回扱いに
    倒すと、前回 rolled-back した窓で初回の差し替えを再実行できてしまう。Codex 指摘 2026-09-23）。
    """
    entries = read_history(path)
    if not entries:
        # read_history が [] を返すのはファイルが存在しないときだけ
        return None
    return entries[-1]


def read_history(path: Path) -> list[dict[str, object]]:
    """全行を検証して、書かれた順に返す。ファイルが無ければ `[]`。

    ⚠ 検証は `read_last` と同じ（読めない・JSON でない・`phase` 不正は `WindowRecordError`）。
    ⚠ **ファイルはあるのに有効な行が0件なら `[]` ではなく `WindowRecordError`。**
    `[]` を返すと `resolve_previous` が `None`＝初回扱いに倒れてしまう。
    """
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError) as exc:
        raise WindowRecordError(f"窓記録を読めません（{path}）: {exc}") from exc
    entries: list[dict[str, object]] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
        except json.JSONDecodeError as exc:
            raise WindowRecordError(
                f"窓記録の行が JSON として読めません（{path}）: {line!r}"
            ) from exc
        if not isinstance(raw, dict):
            raise WindowRecordError(
                f"窓記録の行がオブジェクトではありません（{path}）: {line!r}"
            )
        phase = raw.get("phase")
        if phase not in {p.value for p in WindowPhase}:
            raise WindowRecordError(
                f"窓記録の phase が不明です（{path}）: {phase!r}"
            )
        entries.append(raw)
    if not entries:
        # ⚠ ファイルはあるのに有効な行が1つも無い（追記の途中で止まった・空へ破損した）。
        # 履歴が不明なので「記録なし」＝初回扱いに倒さない（Codex 指摘 2026-09-23）。
        # 中身を確かめて、差し替えが起きていないと判断できたら人がファイルを退避する
        raise WindowRecordError(
            f"窓記録に有効な行がありません（{path}）。履歴が不明なので止めます"
        )
    return entries


def resolve_previous(entries: list[dict[str, object]]) -> PreviousWindow | None:
    """前回窓を決める（B-4b 計画 F3 の表＝設計「次回の読み方」）。

    - 最後の行が `pending` → `WindowRecordError`（差し替えの途中で止まった可能性がある）
    - 最後の行が `committed` → その行が前回
    - 最後の行が `rolled-back` → それより前で最後の `committed`。⚠ 1つも無ければ `None`
      （本番は方式A に戻っている。初回として扱えるかは呼び出し側の `_confirm_method_a` が決める）
    - 行が無い（ファイルが無い）→ `None`

    ⚠ 採用した committed 行の `window` が空でない `list[str]` でなければ
    `WindowRecordError`（推定で埋めない。str をそのまま tuple にすると1文字ずつに分解される）。
    """
    if not entries:
        return None
    last_phase = entries[-1].get("phase")
    if last_phase == WindowPhase.PENDING.value:
        raise WindowRecordError(
            "窓記録の最後の行が pending です（差し替えの途中で止まった可能性があります）。"
            "前回窓を決められないので止めます"
        )
    after_rollback = last_phase == WindowPhase.ROLLED_BACK.value
    for entry in reversed(entries):
        if entry.get("phase") != WindowPhase.COMMITTED.value:
            continue
        window = entry.get("window")
        if (
            not isinstance(window, list)
            or not window
            or not all(isinstance(q, str) for q in window)
        ):
            raise WindowRecordError(
                f"前回の committed 行の window が文字列のリストではありません: {window!r}"
            )
        return PreviousWindow(
            entry=entry, window=tuple(sorted(window)), after_rollback=after_rollback
        )
    return None
