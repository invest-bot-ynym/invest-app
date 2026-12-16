"""米国株式市場（ニューヨーク）の現地時刻とセッション終了判定（Phase 3c-1 D10）。

標準ライブラリだけで判定する（`zoneinfo` は使わない。Windows ではタイムゾーンの
データが別パッケージで、依存として宣言されていないため）。
"""

from datetime import date, datetime, time, timedelta

_SESSION_CLOSE = time(16, 30)


def _nth_sunday(year: int, month: int, n: int) -> date:
    """指定した年月の第n日曜日を返す。"""
    first_of_month = date(year, month, 1)
    days_to_sunday = (6 - first_of_month.weekday()) % 7  # weekday(): 月=0 ... 日=6
    first_sunday = first_of_month + timedelta(days=days_to_sunday)
    return first_sunday + timedelta(weeks=n - 1)


def new_york_offset_hours(utc: datetime) -> int:
    """naive UTC を受け、その時刻の米国東部の UTC からの差（-4 または -5）を返す。

    夏時間 = 3月第2日曜 2:00（現地時刻＝UTC 7:00）〜 11月第1日曜 2:00（現地の夏時間＝UTC 6:00）。
    """
    year = utc.year
    dst_start = datetime.combine(_nth_sunday(year, 3, 2), time.min) + timedelta(hours=7)
    dst_end = datetime.combine(_nth_sunday(year, 11, 1), time.min) + timedelta(hours=6)
    if dst_start <= utc < dst_end:
        return -4
    return -5


def to_new_york(utc: datetime) -> datetime:
    """naive UTC を naive の米国東部現地時刻へ変換する。"""
    return utc + timedelta(hours=new_york_offset_hours(utc))


def is_bar_final(bar_date: date, *, now_utc: datetime) -> bool:
    """bar_date が現地の今日より前なら True。今日なら現地時刻 16:30 以降だけ True。今日より後は False。"""
    now_local = to_new_york(now_utc)
    today_local = now_local.date()
    if bar_date < today_local:
        return True
    if bar_date > today_local:
        return False
    return now_local.time() >= _SESSION_CLOSE
