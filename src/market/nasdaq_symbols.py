"""Nasdaq Trader Symbol Directory の解析。

パイプ区切りのテキストを読むだけ。取得（HTTP）はここでは行わない。
実物の末尾には `File Creation Time: ...` というデータでない行が入るので落とす。

照合キー（symbol）には NASDAQ Symbol を使う。otherlisted.txt の
ACT Symbol は優先株を `ABR$D` のように書き、SEC 側の表記（`ABR-D`）と
合わないため（仕様 2-1-2章）。
"""

from dataclasses import dataclass

_NASDAQ_COLUMNS = (
    "Symbol",
    "Security Name",
    "Market Category",
    "Test Issue",
    "Financial Status",
    "Round Lot Size",
    "ETF",
    "NextShares",
)
_OTHER_COLUMNS = (
    "ACT Symbol",
    "Security Name",
    "Exchange",
    "CQS Symbol",
    "ETF",
    "Round Lot Size",
    "Test Issue",
    "NASDAQ Symbol",
)
_TRAILER_PREFIX = "File Creation Time:"


class SymbolFormatError(Exception):
    """書式が想定と違う。取り込みは中止する（部分的に取り込まない）。"""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class NasdaqSymbol:
    """1銘柄ぶんの属性。適格判定（eligibility.py）の入力になる。"""

    symbol: str
    act_symbol: str | None
    name: str
    exchange: str | None
    is_etf: bool
    is_test_issue: bool
    financial_status: str | None


def _data_lines(text: str) -> list[str]:
    """見出し・空行・末尾のトレーラ行を除いたデータ行だけを返す。"""
    lines = text.replace("\r\n", "\n").split("\n")
    return [
        line
        for line in lines[1:]
        if line.strip() and not line.startswith(_TRAILER_PREFIX)
    ]


def _check_header(text: str, columns: tuple[str, ...], file_name: str) -> None:
    header = text.replace("\r\n", "\n").split("\n")[0]
    if tuple(header.split("|")) != columns:
        raise SymbolFormatError(f"{file_name} の見出しが想定と違います")


def _fields(line: str, count: int, file_name: str, index: int) -> list[str]:
    """列数は完全一致を求める。多くても少なくても書式が変わった合図。"""
    parts = line.split("|")
    if len(parts) != count:
        raise SymbolFormatError(f"{file_name} の{index}行目の列数が想定と違います")
    return parts


def parse_nasdaq_listed(text: str) -> tuple[NasdaqSymbol, ...]:
    """nasdaqlisted.txt を解析する。Exchange 列は無いので None。"""
    file_name = "nasdaqlisted.txt"
    _check_header(text, _NASDAQ_COLUMNS, file_name)
    rows = []
    for index, line in enumerate(_data_lines(text), start=1):
        parts = _fields(line, len(_NASDAQ_COLUMNS), file_name, index + 1)
        rows.append(
            NasdaqSymbol(
                symbol=parts[0].strip(),
                act_symbol=None,
                name=parts[1].strip(),
                exchange=None,
                is_etf=parts[6].strip() == "Y",
                is_test_issue=parts[3].strip() == "Y",
                financial_status=parts[4].strip() or None,
            )
        )
    return tuple(rows)


def parse_other_listed(text: str) -> tuple[NasdaqSymbol, ...]:
    """otherlisted.txt を解析する。symbol は NASDAQ Symbol を採る。"""
    file_name = "otherlisted.txt"
    _check_header(text, _OTHER_COLUMNS, file_name)
    rows = []
    for index, line in enumerate(_data_lines(text), start=1):
        parts = _fields(line, len(_OTHER_COLUMNS), file_name, index + 1)
        act = parts[0].strip()
        rows.append(
            NasdaqSymbol(
                symbol=parts[7].strip() or act,
                act_symbol=act,
                name=parts[1].strip(),
                exchange=parts[2].strip() or None,
                is_etf=parts[4].strip() == "Y",
                is_test_issue=parts[6].strip() == "Y",
                financial_status=None,
            )
        )
    return tuple(rows)
