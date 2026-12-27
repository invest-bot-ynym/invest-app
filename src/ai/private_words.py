"""自分の買値と同じ数字・買った日と同じ日付が、文の中に無いかを調べる（作り直し③ 設計 15 章・計画の判断 14。純粋関数）。

見つけるのは同じ数字と日付だけ（「約 100 ドルで」「去年の暮れに」のような言い方は見つけられない）。
⚠ 長い入力でも遅くならないように、正規表現に入れ子の繰り返しを使わない。
"""

import re
import unicodedata
from bisect import bisect_left
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import date
from fractions import Fraction


@dataclass(frozen=True)
class PrivateValues:
    """照らす相手。`prices` は 1 株の値（ドル）、`days` は日付。"""

    prices: tuple[Fraction, ...]
    days: tuple[date, ...]


_MONTH_NAMES = (
    "january", "february", "march", "april", "may", "june", "july", "august", "september",
    "october", "november", "december",
)  # fmt: skip
_SHORT = "|".join(name[:3] for name in _MONTH_NAMES)
_MONTH = rf"{'|'.join(_MONTH_NAMES)}|(?:sept|{_SHORT})\.?"

# 年・月・日の順の違いは、名前つきの組で受ける（月は数字か英語の名前）
_DATE_PATTERNS = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"(?<!\d)(?P<y>\d{4})(?P<sep>[-/.])(?P<m>\d{1,2})(?P=sep)(?P<d>\d{1,2})(?!\d)",
        r"(?<!\d)(?P<y>\d{4})\s*年\s*(?P<m>\d{1,2})\s*月\s*(?P<d>\d{1,2})\s*日",
        r"(?<!\d)(?P<m>\d{1,2})/(?P<d>\d{1,2})/(?P<y>\d{4})(?!\d)",
        rf"(?<![a-z])(?P<m>{_MONTH})\s*(?P<d>\d{{1,2}})(?:\s*,\s*|\s+)(?P<y>\d{{4}})(?!\d)",
        rf"(?<!\d)(?P<d>\d{{1,2}})\s+(?P<m>{_MONTH})\s+(?P<y>\d{{4}})(?!\d)",
    )
)
# NFKC の後に残る、字の違うハイフン（AI の文は「10‑K」の字をよく使う）
_DASHES = re.compile(r"[‐‑‒–−]")
# 書類の様式の名前（中の数字は数えない）
_FORM_NAME = re.compile(r"(?<![a-z\d])(?:10-[kq]|8-k|20-f|6-k)s?(?![a-z])", re.IGNORECASE)
# 桁区切りは 3 桁ごとに付いたものだけを読む
_NUMBER = re.compile(r"(?:\d{1,3}(?:,\d{3}(?!\d))+|\d+)(?:\.\d+)?")
# 後ろにこの語が続く数字は、値段ではない（空白 1 つまで）
_UNIT_AFTER = re.compile(
    r"[ \t]?(?:%|パーセント|ポイント|倍|億|万|百万|兆|円|年|月|日|か月|カ月|ヶ月|四半期|件|社|頁|ページ)"
)
# ドルの印が前にある数字は、後ろが桁の語（「$50 億」）のときだけ値段ではない（「$50 社内」は値段）
_SCALE_AFTER = re.compile(r"[ \t]?(?:%|パーセント|倍|億|万|百万|兆)")
_LETTERS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ")
# これより長い数字の並びは値段ではない（Fraction に読ませる長さの歯止め）
_NUMBER_MAX = 40

_AROUND = 10
_MAX_HITS = 3


def _to_date(found: re.Match[str]) -> date | None:
    """日付の形の並びを日付にする。ありえない日は None（日付とみなさない）。"""
    month = found["m"]
    if month.isdigit():
        number = int(month)
    else:
        number = next(i for i, name in enumerate(_MONTH_NAMES, start=1) if name.startswith(month.lower()[:3]))
    try:
        return date(int(found["y"]), number, int(found["d"]))
    except ValueError:
        return None


def _dates(text: str) -> Iterator[tuple[tuple[int, int], date]]:
    for pattern in _DATE_PATTERNS:
        for found in pattern.finditer(text):
            day = _to_date(found)
            if day is not None:
                yield found.span(), day


def _letters_before(text: str, start: int) -> str:
    """`start` の直前に続く英字の並び。"""
    head = start
    while head > 0 and text[head - 1] in _LETTERS:
        head -= 1
    return text[head:start]


def _merged(spans: Iterable[tuple[int, int]], gap: int = 0) -> list[tuple[int, int]]:
    """始まりの順に並べ、重なる区間（間が `gap` 以下のものも）を 1 つにする。"""
    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1] + gap:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _prices(text: str, skip: list[tuple[int, int]]) -> Iterator[tuple[tuple[int, int], Fraction]]:
    """値段として読む数字。日付と様式の名前の中・英字が直前に付くもの（USD は除く）・単位が続くものは読まない。

    `skip` は重なりの無い、始まりの順の区間（長い文でも、数字ごとに全部を見ない）。
    """
    starts = [start for start, _ in skip]
    for found in _NUMBER.finditer(text):
        start, end = found.span()
        before = bisect_left(starts, end) - 1  # 数字の終わりより前に始まる、最後の区間
        if end - start > _NUMBER_MAX or (before >= 0 and skip[before][1] > start):
            continue
        if _letters_before(text, start).upper() not in ("", "USD"):
            continue
        dollar = text[max(start - 4, 0) : start].rstrip(" \t").upper().endswith(("$", "USD"))
        if (_SCALE_AFTER if dollar else _UNIT_AFTER).match(text, end):
            continue
        yield (start, end), Fraction(found[0].replace(",", ""))


def private_hits(text: str, values: PrivateValues) -> tuple[str, ...]:
    """当たった所の前後を含む短い抜き出し（NFKC でそろえた文から。重なりは 1 つにする・3 つまで）。"""
    text = _DASHES.sub("-", unicodedata.normalize("NFKC", text))
    dates = list(_dates(text))
    skip = _merged([*(span for span, _ in dates), *(found.span() for found in _FORM_NAME.finditer(text))])
    hits = [span for span, day in dates if day in values.days]
    hits += [span for span, price in _prices(text, skip) if price in values.prices]
    windows = _merged((max(start - _AROUND, 0), min(end + _AROUND, len(text))) for start, end in hits)
    return tuple(" ".join(text[start:end].split()) for start, end in windows[:_MAX_HITS])
