"""1分あたりのクレジット制限。API呼び出しの配分を制御する。

時計と sleep を差し替え可能にしてあるのはテストのため。実時間で
待つテストを書かない。
"""

import time
from collections import deque
from collections.abc import Callable


class CreditLimiter:
    """直近 window 秒の消費が max_credits を超えないよう、acquire で待つ。"""

    def __init__(
        self,
        max_credits: int = 8,
        window_seconds: float = 60.0,
        *,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """初期化。

        max_credits: 直近 window_seconds 秒以内に消費可能なクレジット数
        window_seconds: クレジット枠をリセットする窓の大きさ（秒）
        sleep: 待機用の関数。テストで差し替え可能
        clock: 現在時刻を取得する関数。テストで差し替え可能
        """
        self._max = max_credits
        self._window = window_seconds
        self._sleep = sleep
        self._clock = clock
        self._stamps: deque[tuple[float, int]] = deque()

    def acquire(self, credits: int = 1) -> None:
        """クレジットを消費する。枠が空くまで待つ。空いていれば待たない。

        credits: 消費するクレジット数。max_credits を超える場合は ValueError
        """
        if credits > self._max:
            raise ValueError(f"credits ({credits}) > max_credits ({self._max})")

        while True:
            now = self._clock()
            # ウィンドウの外に出た記録を削除
            while self._stamps and now - self._stamps[0][0] >= self._window:
                self._stamps.popleft()
            # ウィンドウ内の合計クレジット
            total_credits = sum(c for _, c in self._stamps)
            # 今回のクレジットを足したとき、上限以下か？
            if total_credits + credits <= self._max:
                break
            # 次に枠が空く時刻（最も古い記録がウィンドウから出る時刻）
            wait = self._window - (now - self._stamps[0][0])
            if wait > 0:
                self._sleep(wait)
        # タイムスタンプとクレジット数を記録
        self._stamps.append((now, credits))
