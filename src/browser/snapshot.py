"""メモリのスナップショット（設計 docs/specs/2026-12-06-startup-snapshot-design.md）の Python の側。

計画 docs/plans/2026-12-08-browser-runtime-p1.md の Task 9・10。
- `HEALTH_PATHS`: 健全性の確認に出す画面（ビルドが snapshot.json に書く。設計 4-5）
- `save_blockers()`: 保存してよい条件（設計 4-7）のうち Python の側で見るものの、外れた名前
- `reseed()`: 読み戻した直後に乱数の種を入れ直す（設計 4-6）
- `normalize_for_health()`: 健全性の確認の HTML から、回ごとに変わる日付と時刻を除く

⚠ 作る回に動く Python（このモジュールを含む）は `js` を import しない（設計 4-7。JS のオブジェクトへの参照が
残ると、Pyodide の保存の処理が例外で止まる）。
"""

import asyncio
import gc
import os
import random
import re
from collections.abc import Iterable
from typing import Any

# 健全性の確認（設計 4-5）に出す画面。作る回と読み戻す回の両方で、確認用の DB
# （空の personal と、確認用に固定した小さな market）を置いた状態で出し、HTML のハッシュを照らす。
# 架空の場面（?scenario=）の 3 画面と、確認用の market を SQLAlchemy で読むスクリーニング。
# どれも FastAPI の引数の検証（pydantic_core）と Jinja2 の整形を通る（tests/test_browser_snapshot.py が確かめる）
HEALTH_PATHS: tuple[str, ...] = (
    "/?scenario=normal",
    "/holdings?scenario=normal",
    "/history?scenario=normal",
    "/screening",
)

# 保存してよい条件のうち Python の側で見るもの（計画 Task 10 の Interfaces。この順で返す）
BLOCKER_NAMES: tuple[str, ...] = (
    "secret",  # 秘密（合言葉・鍵・個人データ）を受けた
    "lifespan",  # 起動処理（lifespan）を抜けていない
    "tasks",  # 待っている asyncio のタスクか、予約されたタイマーがある
    "open-files",  # 開いたままのファイルがある（ファイル記述子の表を数える）
    "connections",  # DB の貸し出し中の接続がある
    "transaction",  # 終わっていないトランザクションがある
    "engine",  # DB のエンジンを捨てていない
)

# ファイル記述子の一覧を取れないとき（Windows）に数える範囲。0〜2 は標準入出力なので数えない
_FD_RANGE = range(3, 4096)
_fd_baseline: dict[int, tuple[int, int]] = {}


def _fd_candidates() -> list[int]:
    # Emscripten と Linux は /proc/self/fd に開いている番号の一覧がある（番号の上限を決め打ちしない）
    try:
        return sorted(int(name) for name in os.listdir("/proc/self/fd") if name.isdigit())
    except OSError:
        return list(_FD_RANGE)


def open_fds() -> dict[int, tuple[int, int]]:
    """いま開いているファイル記述子（3 以上）と、それが指すファイル（`st_dev`, `st_ino`）の組。

    番号だけでなく指す先も控えるのは、基準のときに開いていた番号が閉じられ、同じ番号で別のファイルが
    開いたままになっている場合も見つけるため。
    """
    found: dict[int, tuple[int, int]] = {}
    for fd in _fd_candidates():
        if fd < 3:
            continue
        try:
            stat = os.fstat(fd)
        except OSError:
            continue  # 一覧を取るために開いたフォルダの番号など、もう閉じたもの
        found[fd] = (stat.st_dev, stat.st_ino)
    return found


def _changed_fds() -> list[int]:
    """基準より後に開いたか、基準のときと別のファイルを指すようになった番号。"""
    return [fd for fd, identity in sorted(open_fds().items()) if _fd_baseline.get(fd) != identity]


def new_open_files() -> list[str]:
    """基準より後に開いて、開いたままのファイル（"番号 パス"）。保存しなかったときの手がかりに出す。"""
    import io

    fds = _changed_fds()
    if not fds:
        return []
    holders: dict[int, list[str]] = {fd: [] for fd in fds}
    for obj in gc.get_objects():
        if isinstance(obj, io.IOBase):
            try:
                if not obj.closed and obj.fileno() in holders:
                    owners = [
                        f"{type(ref).__module__}.{type(ref).__qualname__}"
                        for ref in gc.get_referrers(obj)
                        if not isinstance(ref, list)
                    ]
                    holders[obj.fileno()].append(f"{type(obj).__name__}<-{'|'.join(owners[:4])}")
            except (OSError, ValueError):
                continue
    rows: list[str] = []
    for fd in fds:
        try:
            target = os.readlink(f"/proc/self/fd/{fd}")
        except OSError:
            target = "?"
        rows.append(f"{fd} {target} {','.join(holders[fd]) or '-'}")
    return rows


def release_cached_files() -> None:
    """保存の前に、部品がキャッシュに持ったまま開いているファイルを手放す（設計 4-7 の "open-files"）。

    `importlib.metadata` は、sys.path にある zip（ブラウザでは標準ライブラリの /lib/python314.zip）を
    `zipfile.Path` で開き、`FastPath` のキャッシュに持ったままにする。pydantic が最初の検証で entry_points を
    読むときに起きる（2026-12-08 の e2e で、保存の条件の "open-files" として見つけた）。
    キャッシュを空にして回収すれば閉じる。開いたままのものが残れば、save_blockers が保存を止める。
    """
    import importlib.metadata as metadata

    clear = getattr(getattr(getattr(metadata, "FastPath", None), "__new__", None), "cache_clear", None)
    if callable(clear):
        clear()
    gc.collect()


def record_fd_baseline() -> None:
    """アプリを読む前に開いているファイル記述子を控える（Pyodide 自身が開いているものを数えないため）。"""
    global _fd_baseline
    _fd_baseline = open_fds()


def _current_loop() -> asyncio.AbstractEventLoop | None:
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        pass
    try:
        return asyncio.get_event_loop()
    except RuntimeError:
        return None


def _pending_tasks(loop: asyncio.AbstractEventLoop) -> list[asyncio.Task[Any]]:
    current = asyncio.current_task(loop) if loop.is_running() else None
    return [task for task in asyncio.all_tasks(loop) if task is not current and not task.done()]


def _pending_timers(loop: asyncio.AbstractEventLoop) -> list[Any]:
    # CPython の既定のループは予約したタイマーを `_scheduled` に持つ。Pyodide の WebLoop は持たない
    # （ブラウザのタイマーに直接載せる）ので、そちらは数えられない。保存は lifespan を抜けた後に行い、
    # アプリはタイマーを使わない（Grep で call_later・call_at は 0 件）
    return [handle for handle in getattr(loop, "_scheduled", []) if not handle.cancelled()]


def _shared_engine_alive() -> bool:
    from src.storage.deps import shared_engine

    return bool(shared_engine.cache_info().currsize)


def _live(kind: type) -> Iterable[Any]:
    """メモリの中の `kind` のインスタンス（循環の参照だけで残っているごみは先に回収してから数える）。"""
    return (obj for obj in gc.get_objects() if isinstance(obj, kind))


def _checked_out(engine: Any) -> bool:
    """貸し出し中の接続があるか。数えられないプール（メモリの DB の SingletonThreadPool など）は、あると見なす。

    アプリのエンジンはどれもファイルの SQLite で、既定の QueuePool（`checkedout()` で数えられる）になる。
    """
    checkedout = getattr(engine.pool, "checkedout", None)
    return bool(checkedout()) if callable(checkedout) else True


def save_blockers(loop: asyncio.AbstractEventLoop | None = None) -> list[str]:
    """保存してよい条件（設計 4-7）のうち Python の側で見るものの、外れた名前（`BLOCKER_NAMES` の順）。空なら保存してよい。

    `loop` を渡さなければ、いまのイベントループを見る（Worker では Pyodide の WebLoop）。
    """
    from sqlalchemy.engine import Engine
    from sqlalchemy.orm import Session

    from src.browser import worker_entry

    gc.collect()
    blockers: set[str] = set()
    if worker_entry.secret_received():
        blockers.add("secret")
    if worker_entry.app_is_open():
        blockers.add("lifespan")
    loop = loop if loop is not None else _current_loop()
    if loop is not None and (_pending_tasks(loop) or _pending_timers(loop)):
        blockers.add("tasks")
    if _changed_fds():
        blockers.add("open-files")
    if _shared_engine_alive():
        blockers.add("engine")
    # 接続とトランザクションは、アプリの共有エンジンに限らず、メモリの中のどのエンジン・Session でも数える
    if any(_checked_out(engine) for engine in _live(Engine)):
        blockers.add("connections")
    if any(session.in_transaction() for session in _live(Session)):
        blockers.add("transaction")
    return [name for name in BLOCKER_NAMES if name in blockers]


def reseed() -> None:
    """読み戻した直後に呼ぶ。`random` の既定の生成器と、メモリの中の `random.Random` を全部、OS の乱数から入れ直す。

    部品が import のときに自分で作った生成器（設計 4-6 の列挙）も、型で拾うので漏れない。
    `random.SystemRandom` は状態を持たない（毎回 OS の乱数）ので除く。
    """
    random.seed()
    for obj in gc.get_objects():
        if isinstance(obj, random.Random) and not isinstance(obj, random.SystemRandom):
            obj.seed()


_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_TIME = re.compile(r"\d{1,2}:\d{2}")


def normalize_for_health(html: str) -> str:
    """健全性の確認の HTML から、回ごとに変わる日付（`YYYY-MM-DD`）と時刻（`H:MM`）を固定の文字に置き換える。"""
    return _TIME.sub("HH:MM", _DATE.sub("YYYY-MM-DD", html))
