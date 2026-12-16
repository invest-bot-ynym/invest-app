"""ブラウザで動かすときの目印と、ブラウザにスレッドが無いことへの対応。"""

import os
from typing import Any

import anyio.to_thread

RUNTIME_ENV = "INVESTMENT_DASHBOARD_RUNTIME"
# テンプレートの静的ファイルの参照の前置き（`src/routes/common.py` が import 時に読む）。無ければ "/static"
STATIC_PREFIX_ENV = "INVESTMENT_DASHBOARD_STATIC_PREFIX"
DEFAULT_STATIC_PREFIX = "/static"

_INLINE_MARK = "_investment_dashboard_inline"


def is_browser() -> bool:
    """ブラウザの中（Pyodide）で動いているか。環境変数 `INVESTMENT_DASHBOARD_RUNTIME=browser` のときだけ True。"""
    return os.environ.get(RUNTIME_ENV) == "browser"


async def _run_inline(func: Any, *args: Any, **_kwargs: Any) -> Any:
    """渡された関数を、スレッドへ回さずにその場で呼ぶ（limiter などの指定は無視する）。"""
    return func(*args)


setattr(_run_inline, _INLINE_MARK, True)


def install_inline_threadpool() -> None:
    """同期の `def` のルートや依存を、スレッドへ回さずその場で呼ぶようにする。

    ブラウザの中にはスレッドが無い。Starlette は同期の関数を `anyio.to_thread.run_sync` で
    スレッドへ回すので、それを差し替える（P0 の `boot.py` と同じ）。2 回呼んでも 1 回と同じ。
    """
    if getattr(anyio.to_thread.run_sync, _INLINE_MARK, False):
        return
    setattr(anyio.to_thread, "run_sync", _run_inline)
