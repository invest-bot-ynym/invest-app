"""連邦の祝日の規則（EDGAR は連邦の祝日に提出を受け付けない。P3 判断 28）。

標準ライブラリだけで書く。祝日でない平日に full-index が 1 行も無い日を、失敗として止めるために使う
（`index.filings_for_day`）。固定の日付の祝日が土曜に当たれば前の金曜、日曜なら次の月曜を休みにする
（元日が土曜なら前の年の 12/31）。

⚠ NYSE の休場日（`src/market/us_market_calendar.py`）とは別。聖金曜は連邦の祝日でなく、
大統領の日・コロンブスデー・退役軍人の日は NYSE の休場日でない。
"""

from datetime import date, timedelta
from functools import cache


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    """指定した年月の第 n 回目の曜日（月=0 … 日=6）。"""
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7, weeks=n - 1)


def _last_weekday(year: int, month: int, weekday: int) -> date:
    """指定した年月の最後の曜日。"""
    next_first = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    last = next_first - timedelta(days=1)
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def _observed(day: date) -> date:
    """固定の日付の祝日を平日へ振り替える（土曜なら前の金曜・日曜なら次の月曜）。"""
    if day.weekday() == 5:
        return day - timedelta(days=1)
    if day.weekday() == 6:
        return day + timedelta(days=1)
    return day


@cache
def _holidays_of(year: int) -> frozenset[date]:
    """その年の規則の祝日（振り替えた後の日付）。元日が土曜なら前の年の 12/31 が入る。"""
    return frozenset(
        {
            _observed(date(year, 1, 1)),  # 元日
            _nth_weekday(year, 1, 0, 3),  # キング牧師の日（1 月の第 3 月曜）
            _nth_weekday(year, 2, 0, 3),  # 大統領の日（2 月の第 3 月曜）
            _last_weekday(year, 5, 0),  # メモリアルデー（5 月の最後の月曜）
            _observed(date(year, 6, 19)),  # ジューンティーンス
            _observed(date(year, 7, 4)),  # 独立記念日
            _nth_weekday(year, 9, 0, 1),  # レイバーデー（9 月の第 1 月曜）
            _nth_weekday(year, 10, 0, 2),  # コロンブスデー（10 月の第 2 月曜）
            _observed(date(year, 11, 11)),  # 退役軍人の日
            _nth_weekday(year, 11, 3, 4),  # 感謝祭（11 月の第 4 木曜）
            _observed(date(year, 12, 25)),  # クリスマス
        }
    )


def is_federal_holiday(day: date) -> bool:
    """連邦の祝日（振り替えた後の休みの日）か。"""
    # 翌年の元日が土曜なら、その休みは今年の 12/31 に来る
    return day in _holidays_of(day.year) or day in _holidays_of(day.year + 1)
