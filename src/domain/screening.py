"""候補の画面（`/screening`）の市場の区別。"""

from enum import StrEnum


class Market(StrEnum):
    """市場。値は URL の ?market= にそのまま使う。"""

    US = "us"
    JP = "jp"
