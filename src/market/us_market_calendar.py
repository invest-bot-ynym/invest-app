"""NYSE の休場日の規則と取引日（P3 Task 2。判断 11）。

取引日は、この規則で決める（取得した日足の日付からは決めない）。標準ライブラリだけで書く。
規則に無い臨時の休場は `EXTRA_CLOSED_DAYS` に日付を足す（足すまで、その日で判定は保留のまま）。
"""

from datetime import UTC, date, datetime, timedelta
from functools import lru_cache

from src.market.us_market_time import is_bar_final, to_new_york

# 規則に無い臨時の休場（初めは空。国葬・災害など）。足したら配置し直す
EXTRA_CLOSED_DAYS: frozenset[date] = frozenset()


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    """指定した年月の第 n 回目の曜日（月=0 … 日=6）。"""
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7, weeks=n - 1)


def _last_weekday(year: int, month: int, weekday: int) -> date:
    """指定した年月の最後の曜日。"""
    if month == 12:
        next_first = date(year + 1, 1, 1)
    else:
        next_first = date(year, month + 1, 1)
    last = next_first - timedelta(days=1)
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def _easter(year: int) -> date:
    """グレゴリオ暦の復活祭（匿名グレゴリオ法）。"""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    el = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * el) // 451
    month, day = divmod(h + el - 7 * m + 114, 31)
    return date(year, month, day + 1)


def _observed(day: date) -> date:
    """固定の日付の休場を平日へ振り替える（日曜なら次の月曜・土曜なら前の金曜）。"""
    if day.weekday() == 6:
        return day + timedelta(days=1)
    if day.weekday() == 5:
        return day - timedelta(days=1)
    return day


@lru_cache(maxsize=None)  # 年ごとの結果を覚える（速さのため。結果は変わらない）
def _rule_holidays(year: int) -> frozenset[date]:
    holidays = {
        _nth_weekday(year, 1, 0, 3),  # キング牧師の日（1 月の第 3 月曜）
        _nth_weekday(year, 2, 0, 3),  # ワシントン誕生日（2 月の第 3 月曜）
        _easter(year) - timedelta(days=2),  # 聖金曜日
        _last_weekday(year, 5, 0),  # メモリアルデー（5 月の最後の月曜）
        _observed(date(year, 7, 4)),  # 独立記念日
        _nth_weekday(year, 9, 0, 1),  # レイバーデー（9 月の第 1 月曜）
        _nth_weekday(year, 11, 3, 4),  # 感謝祭（11 月の第 4 木曜）
        _observed(date(year, 12, 25)),  # クリスマス
    }
    # ジューンティーンスは 2022 年から（2021 年以前は休場日にしない）
    if year >= 2022:
        holidays.add(_observed(date(year, 6, 19)))
    # 元日: 日曜なら次の月曜。土曜は振り替えない（前年の 12/31 は休場にしない）
    new_year = date(year, 1, 1)
    if new_year.weekday() == 6:
        holidays.add(new_year + timedelta(days=1))
    elif new_year.weekday() != 5:
        holidays.add(new_year)
    return frozenset(holidays)


def is_nyse_holiday(day: date) -> bool:
    """規則の休場日、または `EXTRA_CLOSED_DAYS` にある日（週末かどうかは見ない）。"""
    return day in EXTRA_CLOSED_DAYS or day in _rule_holidays(day.year)


def is_trading_day(day: date) -> bool:
    """平日で、休場日でない。"""
    return day.weekday() < 5 and not is_nyse_holiday(day)


def trading_days(after: date, through: date) -> tuple[date, ...]:
    """`after` より後・`through` 以前の取引日を古い順に返す。"""
    days: list[date] = []
    day = after + timedelta(days=1)
    while day <= through:
        if is_trading_day(day):
            days.append(day)
        day += timedelta(days=1)
    return tuple(days)


def expected_bar_date(now_utc: datetime) -> date:
    """足が確定しているはずの最新の取引日（naive UTC を受ける。時差つきなら UTC にしてから使う）。

    現地の今日が取引日で 16:30 以後なら今日、そうでなければ直前の取引日。
    """
    if now_utc.tzinfo is not None:
        now_utc = now_utc.astimezone(UTC).replace(tzinfo=None)
    today = to_new_york(now_utc).date()
    if is_trading_day(today) and is_bar_final(today, now_utc=now_utc):
        return today
    day = today - timedelta(days=1)
    while not is_trading_day(day):
        day -= timedelta(days=1)
    return day
