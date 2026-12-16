"""外部への取得。レート制限・再試行・User-Agent をここに集める（仕様 5-7章）。

呼び出し箇所ごとに待ち時間を書かない。全ての取得がこの1つの
レートリミッターを通ることで、実際の秒間リクエスト数が守られる。

時計と sleep を差し替え可能にしてあるのはテストのため。実時間で
待つテストを書かない。
"""

import math
import os
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path

import httpx2

_RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
# Retry-After は相手が自由に設定できる値。上限を設けないと、例えば
# 86400（1日）を返されただけで1日眠り続け、しかも実行ロックを掴んだまま
# なので次回の起動もできなくなる
_MAX_RETRY_WAIT = 60.0


class FetchError(Exception):
    """取得に失敗した。取り込みは中止する（部分的に取り込まない）。

    status は HTTP ステータス（通信エラーなど HTTP 以前の失敗は 0）。
    呼び出し側が失敗の種類（404 など）を見分けられるように持つ。
    """

    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


class RateLimiter:
    """直近1秒間のリクエスト数を max_per_second に抑える。"""

    def __init__(
        self,
        max_per_second: int,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_per_second < 1:
            raise ValueError("max_per_second は 1 以上にしてください")
        self._max = max_per_second
        self._sleep = sleep
        self._clock = clock
        self._stamps: deque[float] = deque()

    def acquire(self) -> None:
        """枠が空くまで待つ。空いていれば待たない。

        sleep が早期復帰（シグナル割り込み等）しても枠を超えないよう、
        「空き枠ができるまで」を while で繰り返し確認する。
        """
        while True:
            now = self._clock()
            while self._stamps and now - self._stamps[0] >= 1.0:
                self._stamps.popleft()
            if len(self._stamps) < self._max:
                break
            wait = 1.0 - (now - self._stamps[0])
            if wait > 0:
                self._sleep(wait)
        self._stamps.append(now)


def _retry_wait(
    response: httpx2.Response, attempt: int, backoff: float
) -> float:
    """Retry-After があれば従う。無ければ指数バックオフ。

    Retry-After は相手が自由に設定できる値なので、負値や NaN のような
    「float() には成功するが sleep には渡せない値」も指数バックオフへ
    フォールバックする（時刻形式のような解析失敗と同じ扱い）。
    """
    header = response.headers.get("Retry-After")
    if header:
        try:
            seconds = float(header)
        except ValueError:
            seconds = None
        if seconds is not None and math.isfinite(seconds) and seconds >= 0:
            return min(seconds, _MAX_RETRY_WAIT)
    # ⚠ mypy は int ** int を Any と見る（負の指数だと float になりうるため、
    # typeshed の __pow__ が Any を返す）。attempt は必ず 0 以上なので結果は int。
    # 注釈で確定させる（⚠ 値は変わらない）
    factor: int = 2**attempt
    return backoff * factor


def fetch_text(
    url: str,
    *,
    user_agent: str,
    limiter: RateLimiter,
    client: httpx2.Client,
    max_attempts: int = 3,
    backoff: float = 1.0,
    timeout: float = 60.0,
    sleep: Callable[[float], None] = time.sleep,
) -> str:
    """本文を文字列で返す。試行を使い切っても駄目なら FetchError。

    max_attempts は**初回を含む総試行回数**（3 なら最大3回叩く）。
    「再試行の回数」と読み違えると回数が1つずれるので retries とは呼ばない。

    通信エラー（接続失敗・タイムアウト）も FetchError にする。
    素の httpx2.HTTPError を外へ出すと、呼び出し側（submissions の取り込み等）が
    捕まえられず「1項目だけ失敗して続行」の約束が壊れる。
    """
    if max_attempts < 1:
        raise ValueError("max_attempts は 1 以上にしてください")

    last_status = 0
    for attempt in range(max_attempts):
        limiter.acquire()
        try:
            response = client.get(
                url, headers={"User-Agent": user_agent}, timeout=timeout
            )
        except httpx2.HTTPError as exc:
            if attempt < max_attempts - 1:
                sleep(backoff * (2**attempt))
                continue
            raise FetchError("取得できませんでした（通信エラー）") from exc
        if response.status_code == 200:
            return response.text
        last_status = response.status_code
        if response.status_code not in _RETRYABLE_STATUS:
            break
        if attempt < max_attempts - 1:
            sleep(_retry_wait(response, attempt, backoff))
    raise FetchError(
        f"取得できませんでした（HTTP {last_status}）", status=last_status
    )


def fetch_to_file(
    url: str,
    dest: Path,
    *,
    user_agent: str,
    limiter: RateLimiter,
    client: httpx2.Client,
    max_attempts: int = 3,
    backoff: float = 1.0,
    # ⚠ zip は 60〜128MB なので、テキスト取得より長い既定にする
    timeout: float = 300.0,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """URL の中身をストリームで `dest` へ書き、書いたバイト数を返す。

    ⚠ `fetch_text` と違い `response.text` を経由しない（計画 D3）。
    128MB をメモリへ載せないため。
    ⚠ 失敗したときは `dest` を作らない（途中の中身を「取得できた」と誤読させない）。
    ⚠ 一時ファイルは `dest` と同じディレクトリへ置く（別ボリュームだと rename が
    コピーに落ちて原子的でなくなる）。試行ごとに一時ファイル名を作り直すので、
    前回の書きかけが次回の中身へ混ざることはない。

    max_attempts / backoff / sleep の作法は fetch_text と同じ（再実装しない）。
    """
    if max_attempts < 1:
        raise ValueError("max_attempts は 1 以上にしてください")

    last_status = 0
    for attempt in range(max_attempts):
        limiter.acquire()
        tmp_path = dest.with_name(f".{dest.name}.{os.getpid()}.{attempt}.tmp")
        try:
            with client.stream(
                "GET", url, headers={"User-Agent": user_agent}, timeout=timeout
            ) as response:
                if response.status_code == 200:
                    written = 0
                    with tmp_path.open("wb") as f:
                        for chunk in response.iter_bytes():
                            f.write(chunk)
                            written += len(chunk)
                    os.replace(tmp_path, dest)
                    return written
                last_status = response.status_code
                retryable = response.status_code in _RETRYABLE_STATUS
        except httpx2.HTTPError as exc:
            if attempt < max_attempts - 1:
                sleep(backoff * (2**attempt))
                continue
            raise FetchError("取得できませんでした（通信エラー）") from exc
        finally:
            # ⚠ ここを `except httpx2.HTTPError` の側だけに置かない。
            # **書き込みの失敗（ディスク不足・権限）は `OSError`** で、
            # それは捕まえずに外へ出す方針なので、`finally` でないと
            # 一時ファイルが残る。⚠ 一時ファイル名には pid と試行番号が
            # 入るので、残ると毎回別名で蓄積する（zip は 60〜128MB）。
            # ⚠ 成功時は `os.replace` で tmp が消えているので、ここは何もしない。
            tmp_path.unlink(missing_ok=True)
        if not retryable:
            break
        if attempt < max_attempts - 1:
            sleep(_retry_wait(response, attempt, backoff))
    raise FetchError(
        f"取得できませんでした（HTTP {last_status}）", status=last_status
    )
