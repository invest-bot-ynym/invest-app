"""四半期の full-index（form.idx）から、その日の提出の一覧を取り出す（P3 Task 5・判断 28）。

`https://www.sec.gov/Archives/edgar/full-index/<年>/QTR<n>/form.idx`（転送は gzip で約 3.6 MB）。
daily-index は日によって出ないことがある（2026-12-07〜12-11 の 5 日が 403 だった。Task 0）ので、
こちらを使う。どの日まで入っているかは、見出しの `Last Data Received: <月の名前> <日>, <年>` が示す。

行の解析は P0 の道具（`tools/browser_p0/sec_daily.py` の `_parse_row`）と同じ読み方で、右の 3 つ
（CIK・提出日・ファイル名）を空白で切り出し、残りの先頭から最初の「2 つ続きの空白」までを様式とする。
正規表現の後戻りを使わないので、行の長さに比例する時間で終わる。違うのは提出日の書式（`YYYY-MM-DD`）だけ。
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

from src.market.http import FetchError
from src.market.sec_daily import SecDailyError
from src.market.sec_daily.holidays import is_edgar_closed
from src.scoring.point_in_time import ALLOWED_FORMS

FULL_INDEX_URL = "https://www.sec.gov/Archives/edgar/full-index/{year}/QTR{quarter}/form.idx"

_MONTHS = {
    name: number
    for number, name in enumerate(
        (
            "January", "February", "March", "April", "May", "June",
            "July", "August", "September", "October", "November", "December",
        ),
        start=1,
    )
}  # fmt: skip
# ⚠ 空白は ASCII の半角の空白とタブだけ。数字は ASCII の 0-9 だけ（`\s`・`\d`・`isspace`・`rsplit(None)` は
# NBSP・NEL・全角の数字なども通すので使わない）
_BLANKS = " \t"
_COLUMNS = ("Form Type", "Company Name", "CIK", "Date Filed", "File Name")
_LAST_DATA_RE = re.compile(r"Last Data Received:[ \t]+([A-Za-z]+)[ \t]+([0-9]{1,2}),[ \t]+([0-9]{4})")
_FILED_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_CIK_RE = re.compile(r"[0-9]{1,10}")
# 様式と会社名の境目（様式の列は幅 17 で、"SC 13G/A" のように空白を 1 つ含む様式もある）
_TWO_SPACES = re.compile(r"[ \t]{2}")
# 見出しの日付は「最後に処理した日」で、SEC が前の日を後から作り直すと戻る（2026-12-31 は、12-30 の行が全部
# あるのに見出しが 12-29 だった）。その後の日の行を、壊れた一覧とみなさずに待つ日数（連休を挟んでも足りる長さ）
MAX_DAYS_AFTER_HEADER = 7


@dataclass(frozen=True)
class Filing:
    """full-index の 1 行（提出 1 件）。"""

    cik: int
    form: str
    filed: date
    path: str

    @property
    def accn(self) -> str:
        """`edgar/data/<cik>/<accn>.txt` の accn。"""
        return self.path.rsplit("/", 1)[-1].removesuffix(".txt")


@dataclass(frozen=True)
class FullIndex:
    """四半期の full-index。`rows` は全部の様式を持つ（絞るのは `filings_for_day`）。"""

    last_data_received: date
    rows: tuple[Filing, ...]


def quarter_of(day: date) -> tuple[int, int]:
    """（年, 四半期）。四半期は 1〜4。"""
    return day.year, (day.month - 1) // 3 + 1


def _rsplit_blanks(line: str, count: int) -> tuple[str, ...] | None:
    """右から `count` 個の項目を ASCII の空白（半角の空白・タブ）で切り出す。（残り, 項目…）の順。足りなければ None。

    行の長さに比例する時間で終わる。
    """
    rest = line.rstrip(_BLANKS)
    tail: list[str] = []
    for _ in range(count):
        cut = max(rest.rfind(" "), rest.rfind("\t"))
        if cut < 0:
            return None
        tail.append(rest[cut + 1 :])
        rest = rest[:cut].rstrip(_BLANKS)
    tail.reverse()
    return (rest, *tail)


def _parse_row(line: str) -> tuple[str, int, str, str] | None:
    """1 行を（様式・CIK・提出日・パス）に分ける。形が読めなければ None。提出日の中身はここでは見ない。"""
    parts = _rsplit_blanks(line, 3)
    if parts is None:
        return None
    rest, cik, day, path = parts
    if not (_CIK_RE.fullmatch(cik) and _FILED_RE.fullmatch(day)):
        return None
    if not rest or rest[0] in _BLANKS:
        return None
    gap = _TWO_SPACES.search(rest)
    if gap is None:
        return None
    return rest[: gap.start()].strip(_BLANKS), int(cik), day, path


def _parse_last_data_received(lines: list[str]) -> date:
    for line in lines:
        if not line.startswith("Last Data Received:"):
            continue
        match = _LAST_DATA_RE.fullmatch(line.rstrip(_BLANKS))
        if match is None or match.group(1) not in _MONTHS:
            raise SecDailyError(f"full-index の Last Data Received が読めない: {line[:80]!r}")
        try:
            return date(int(match.group(3)), _MONTHS[match.group(1)], int(match.group(2)))
        except ValueError as exc:
            raise SecDailyError(f"full-index の Last Data Received の日付が不正: {line[:80]!r}") from exc
    raise SecDailyError("full-index に Last Data Received の見出しが無い")


def parse_full_index(text: str) -> FullIndex:
    """full-index の本文を読む。見出し・列の見出し・行の日付のどれかが想定と違えば `SecDailyError`。

    改行は `\\n` だけ（行末の `\\r` は 1 つ落とす。CRLF も LF も読める）。`splitlines` は NEL・LS・FF などでも
    割れ、会社名にその文字が 1 つあるだけで四半期の取り込みが止まるので使わない。
    形が変わったときに黙って 0 件にならず、止まって知らせるため、読めない行が 1 行でもあれば失敗にする。
    行の提出日が見出しの `Last Data Received` より `MAX_DAYS_AFTER_HEADER` 日を超えて後のときも失敗にする
    （一覧が壊れている）。それより近い後の日の行は残す。使うのは、見出しがその日に届いた回（`filings_for_day`）。
    `text` が str でなければ `SecDailyError`。
    """
    if not isinstance(text, str):
        raise SecDailyError(f"full-index の本文が文字列でない: {type(text).__name__}")
    lines = [line.removesuffix("\r") for line in text.split("\n")]
    last = _parse_last_data_received(lines)
    try:
        header = next(i for i, line in enumerate(lines) if line.startswith("Form Type"))
    except StopIteration:
        raise SecDailyError("full-index に列の見出し（Form Type … File Name）が無い") from None
    # 列の見出しは 5 つの名前がこの順で全部あること（欠けや入れ替わりは、行の読み方が変わった印）
    position = 0
    for column in _COLUMNS:
        found = lines[header].find(column, position)
        if found < 0:
            raise SecDailyError(
                f"full-index の列の見出しに {column!r} が無い（または順序が違う）: {lines[header][:120]!r}"
            )
        position = found + len(column)
    if header + 1 >= len(lines) or not lines[header + 1].startswith("-----"):
        raise SecDailyError("full-index の列の見出しの下に区切り（---）が無い")
    rows: list[Filing] = []
    for line in lines[header + 2 :]:
        if not line.strip(_BLANKS):
            continue
        parsed = _parse_row(line)
        if parsed is None:
            raise SecDailyError(f"full-index の読めない行: {line[:120]!r}")
        form, cik, filed_text, path = parsed
        try:
            filed = date.fromisoformat(filed_text)
        except ValueError as exc:
            raise SecDailyError(f"full-index の行の提出日が不正: {line[:120]!r}") from exc
        if (filed - last).days > MAX_DAYS_AFTER_HEADER:
            raise SecDailyError(
                f"full-index の行の提出日が Last Data Received（{last}）より {MAX_DAYS_AFTER_HEADER} 日を超えて後: "
                f"{line[:120]!r}"
            )
        rows.append(Filing(cik=cik, form=form, filed=filed, path=path))
    return FullIndex(last_data_received=last, rows=tuple(rows))


def filings_for_day(index: FullIndex, day: date) -> tuple[Filing, ...] | None:
    """その日の提出のうち、財務の計算に使う様式（`ALLOWED_FORMS` の 4 つ）の行。

    - `day` が `Last Data Received` より後なら、行があっても `None`（まだ出ていない。追いつきを止める。失敗にしない。
      作りかけの日を済みにしないため、見出しがその日に届くのを待つ）
    - `Last Data Received` 以前の、休みでない平日に、様式を問わず 1 行も無ければ `SecDailyError`
      （一覧が欠けているか、形が変わっているか、一覧に無い臨時の休み）
    - EDGAR の休みの日（`holidays.is_edgar_closed`）・週末は空
    """
    if day > index.last_data_received:
        return None
    on_day = [row for row in index.rows if row.filed == day]
    if not on_day:
        if day.weekday() < 5 and not is_edgar_closed(day):
            raise SecDailyError(
                f"{day} は休みでない平日なのに、full-index に 1 行も無い"
                "（一覧の欠け・形の変更、または src/market/sec_daily/holidays.py の EXTRA_CLOSED_DAYS に無い臨時の休み）"
            )
        return ()
    return tuple(row for row in on_day if row.form in ALLOWED_FORMS)


def fetch_quarter_index(year: int, quarter: int, fetch: Callable[[str], str]) -> FullIndex:
    """その四半期の full-index を取って読む。取れなければ（200 でなければ）`SecDailyError`。

    fetch は解いた後の str を返す（本番は `src/market/http.py` の `fetch_text`。転送の gzip は
    HTTP クライアントが解く）。str でない本文は `parse_full_index` が `SecDailyError` にする。
    """
    url = FULL_INDEX_URL.format(year=year, quarter=quarter)
    try:
        body = fetch(url)
    except FetchError as exc:
        raise SecDailyError(f"full-index を取れません（{year} 年第 {quarter} 四半期）: {exc.message}") from exc
    return parse_full_index(body)
