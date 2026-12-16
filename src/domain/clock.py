"""JST（日本標準時）の定義。

storage 層が「今日」を JST で求めるために使う。src/view/format.py にも
同じ意味の `JST` があったが、storage から view を import するのは層として
不自然なので、こちら（domain 側）を定義の正本にし、format.py 側は
ここから import するだけにした（3d-2 Task 1）。
"""

from datetime import date, datetime, timedelta, timezone

# 日本にDSTはないため固定オフセットで足りる（tzdata非依存）
JST = timezone(timedelta(hours=9))


def today_jst() -> date:
    """現在時刻を JST へ変換した暦日。"""
    return datetime.now(JST).date()
