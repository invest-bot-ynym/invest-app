"""SEC の company_tickers.json の解析。

形は「連番の文字列キー → {cik_str, ticker, title}」。
ティッカーと CIK の対応表であって、投資可能な普通株の一覧ではない
（仕様 2-1-2章）。適格判定は eligibility.py が行う。
"""

import json
from dataclasses import dataclass


class TickerFormatError(Exception):
    """書式が想定と違う。取り込みは中止する。"""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class SecTicker:
    """SEC が持つティッカーと CIK の対応1件。"""

    cik: int
    ticker: str
    title: str


def parse_company_tickers(payload: str) -> tuple[SecTicker, ...]:
    """ティッカーが空の行は落とす。大文字へ揃える。"""
    try:
        raw = json.loads(payload)
    except ValueError as exc:
        raise TickerFormatError("company_tickers.json を読めません") from exc

    if not isinstance(raw, dict):
        # 配列などが返ってきたとき。.values() で AttributeError にせず
        # 宣言どおり TickerFormatError で返す
        raise TickerFormatError("company_tickers.json の中身が想定と違います")

    rows = []
    for entry in raw.values():
        try:
            cik = int(entry["cik_str"])
            ticker = str(entry["ticker"]).strip().upper()
            title = str(entry["title"]).strip()
        except (KeyError, TypeError, ValueError) as exc:
            raise TickerFormatError(
                "company_tickers.json の中身が想定と違います"
            ) from exc
        if not ticker:
            continue
        rows.append(SecTicker(cik=cik, ticker=ticker, title=title))
    return tuple(rows)
