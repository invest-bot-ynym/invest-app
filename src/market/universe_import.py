"""銘柄マスタの取り込み（仕様 3章のデータフロー 月1回の段）。

取得は fetch として受け取る。ここが URL を知っていて、
HTTP の組み立ては知らない——テストがネットワークに触らずに済む。

3つを全部取ってから判定する。1つでも取得・解析に失敗したら
例外を投げ、DB には何も書かない（中途半端な母集団を残さない）。
"""

from collections.abc import Callable
from datetime import datetime

from sqlalchemy.orm import Session

from src.market.eligibility import judge_universe
from src.market.nasdaq_symbols import parse_nasdaq_listed, parse_other_listed
from src.market.sec_tickers import parse_company_tickers
from src.storage.securities_repo import ReplaceResult, replace_securities

NASDAQ_LISTED_URL = "https://www.nasdaqtrader.com/dynamic/symdir/nasdaqlisted.txt"
OTHER_LISTED_URL = "https://www.nasdaqtrader.com/dynamic/symdir/otherlisted.txt"
COMPANY_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"


def import_universe(
    session: Session,
    *,
    fetch: Callable[[str], str],
    now: datetime | None = None,
) -> ReplaceResult:
    """母集団を取り込んで全置換する。"""
    nasdaq = parse_nasdaq_listed(fetch(NASDAQ_LISTED_URL))
    other = parse_other_listed(fetch(OTHER_LISTED_URL))
    sec_tickers = parse_company_tickers(fetch(COMPANY_TICKERS_URL))
    judged = judge_universe(nasdaq + other, sec_tickers)
    return replace_securities(session, judged, now=now)
