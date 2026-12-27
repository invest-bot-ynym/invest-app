"""開かなかった日を古い順に 1 日ずつたどる決まり（判定の書き手が使う。DB は読まない）。

取引日は `us_market_calendar` の規則で決め、日足の日付からは決めない（欠けた日を推定で飛ばすと、
欠けを飛ばした判定が確定するため）。
"""

from collections.abc import Callable, Iterator
from datetime import date, timedelta

from src.market import us_market_calendar

# 1 回の契機で 1 銘柄に保存する取引日の上限（続きは次の契機）
MAX_DAYS_PER_INSTRUMENT = 30
# 保留を解くのに要る日足の本数の下限と上限（上限は Twelve Data の 1 回の上限）
MIN_BARS = 300
MAX_BARS = 5000


def unsaved_days(
    last: date | None, latest: date, *, available: Callable[[date], bool]
) -> Iterator[tuple[date, bool]]:
    """まだ保存していない取引日を古い順に、（日, その日の足がそろっているか）で出す。

    開始日は最後の判定日 `last` の翌取引日（判定が無ければ `latest` だけ）。足がそろっている
    （その日の SPY の足と銘柄の足がある）かは、呼ぶ側が `available` で返す。
    """
    days = (latest,) if last is None else us_market_calendar.trading_days(last, latest)
    for day in days:
        yield day, available(day)


def needed_bars(oldest: date | None, through: date) -> int:
    """保留を解くのに要る日足の本数（300 ＋ `oldest` から `through` までの取引日の数。上限 5000）。

    `oldest` はいちばん古い保留の開始日（保留が無ければ None で 300 本）。
    """
    if oldest is None:
        return MIN_BARS
    span = len(us_market_calendar.trading_days(oldest - timedelta(days=1), through))
    return min(MAX_BARS, MIN_BARS + span)
