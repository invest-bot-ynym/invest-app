"""貼り戻した回答の切り出し（作り直し③ 設計 7-1。純粋関数。DB にもテンプレートにも触れない）。

中身の良し悪しは判断しない。5 つの見出しと論点の行を取り出すだけ。取れなかった項目は None
（原文は別に保存する）。見出しが 1 つも無ければ、全部が取れなかった扱いになる。
"""

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from src.ai.points import Point
from src.ai.readings import (
    ASPECT_WORDS,
    DIRECTION_LABEL,
    UNREAD,
    Direction,
    PointReading,
)

ANSWER_MAX = 50_000

_GIST = "要点"
_POINTS = "論点ごとの読み"
_COUNTER = "逆の見方"
_UNKNOWNS = "資料から言えないこと"
_NEXT = "次に確かめる事実"
_HEADINGS = (_GIST, _POINTS, _COUNTER, _UNKNOWNS, _NEXT)

# 見出しの行の先頭から取り除く文字
_HEADING_STRIP_CHARS = "#* \t"
# 見出しの名前の直後に来てよい文字。ほかの文字（「要点は…」の「は」など）が続く行は地の文
_HEADING_TAIL_CHARS = "（(:：* \t　"

_CODE_NAME = "照合の印"
_CODE_LINES = 5
_CODE_RE = re.compile(r"(?<![0-9A-Za-z])[0-9A-Za-z]{6}(?![0-9A-Za-z])")

_ROW_STRIP_CHARS = "-*| \t　｜・`"
_ROW_RE = re.compile(r"[Pp]\s*(\d{1,2})(?!\d)")
_BAR_RE = re.compile(r"[|｜]")
_CELL_STRIP_CHARS = " \t　*`「」。、."
# 前に英字があるもの（「FCF 690 億」「ETF 30%」）は番号ではない
_REF_RE = re.compile(r"(?<![A-Za-z])([FM])\s*(\d{1,3})(?!\d)")
_SPACES_RE = re.compile(r"\s+")


@dataclass(frozen=True)
class ParsedAnswer:
    """`rows` は論点の番号（P1…）→ 読み。本文に無い番号の行もそのまま入る。"""

    match_code: str | None
    gist: str | None
    rows: Mapping[str, PointReading]
    counter_view: str | None
    unknowns: str | None
    next_facts: str | None


def normalize_answer_text(raw: str) -> str:
    """改行を LF にそろえて前後の空白を落とす。長さの上限は、この後の文字数で見る。"""
    return raw.replace("\r\n", "\n").replace("\r", "\n").strip()


def _heading(line: str, names: Sequence[str]) -> str | None:
    text = line.lstrip(_HEADING_STRIP_CHARS)
    for name in names:
        if text.startswith(name):
            tail = text[len(name) :]
            if not tail or tail[0] in _HEADING_TAIL_CHARS:
                return name
    return None


def sections_of(lines: Sequence[str], names: Sequence[str]) -> dict[str, list[str]]:
    """`names` の見出しの名前 → その下の行。同じ見出しが 2 度出たら最初のものを採る。"""
    found: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in lines:
        name = _heading(line, names)
        if name is None:
            if current is not None:
                current.append(line)
            continue
        current = []
        found.setdefault(name, current)
    return found


def section_body(sections: Mapping[str, list[str]], name: str) -> str | None:
    return "\n".join(sections.get(name, ())).strip() or None


def match_code_of(lines: Sequence[str]) -> str | None:
    """最初の数行に書かれた照合の印。"""
    for line in [line for line in lines if line.strip()][:_CODE_LINES]:
        text = unicodedata.normalize("NFKC", line).lstrip(_HEADING_STRIP_CHARS)
        if text.startswith(_CODE_NAME):
            found = _CODE_RE.search(text[len(_CODE_NAME) :])
            return None if found is None else found.group().upper()
    return None


def ref_numbers(text: str) -> tuple[str, ...]:
    """`F1`・`Ｆ０１` を `F01` の形にそろえて、出てきた順に重なりなく返す。"""
    found = _REF_RE.findall(unicodedata.normalize("NFKC", text))
    return tuple(dict.fromkeys(f"{letter}{int(number):02d}" for letter, number in found))


def _joined(text: str) -> str:
    """語の間の空白を外す（「A が強い」と「Aが強い」を同じ語として照らす）。"""
    return _SPACES_RE.sub("", text)


def _direction(cell: str, words: Sequence[Direction]) -> Direction | None:
    text = _joined(unicodedata.normalize("NFKC", cell).strip(_CELL_STRIP_CHARS))
    return next((word for word in words if _joined(DIRECTION_LABEL[word]) == text), None)


def _rows(lines: Sequence[str], words: Sequence[Direction]) -> dict[str, PointReading]:
    rows: dict[str, PointReading] = {}
    for line in lines:
        text = line.strip(_ROW_STRIP_CHARS)
        cells = _BAR_RE.split(text, maxsplit=3)
        number = _ROW_RE.match(unicodedata.normalize("NFKC", cells[0]))
        if number is None:
            continue
        key = f"P{int(number.group(1))}"
        if rows.get(key, UNREAD) is not UNREAD:  # 読めた行が 2 つあれば最初。型の行の写しは読めない行になる
            continue
        direction = _direction(cells[1], words) if len(cells) == 4 else None
        if direction is None:
            rows[key] = UNREAD
            continue
        rows[key] = PointReading(direction, ref_numbers(cells[2]), cells[3].strip(" \t　*"))
    return rows


def parse_answer(raw_text: str, words: Sequence[Direction] = ASPECT_WORDS) -> ParsedAnswer:
    """`words` は、その種類の本文で答えてよい向きの語。ほかの語の行は読み取れなかった扱い。"""
    lines = normalize_answer_text(raw_text).split("\n")
    sections = sections_of(lines, _HEADINGS)
    return ParsedAnswer(
        match_code=match_code_of(lines),
        gist=section_body(sections, _GIST),
        rows=_rows(sections.get(_POINTS, ()), words),
        counter_view=section_body(sections, _COUNTER),
        unknowns=section_body(sections, _UNKNOWNS),
        next_facts=section_body(sections, _NEXT),
    )


def readings_of(parsed: ParsedAnswer, points: Sequence[Point]) -> dict[str, PointReading]:
    """立てた論点の全部について、鍵 → 読み。行が無い論点は読み取れなかった扱い。"""
    return {point.key: parsed.rows.get(point.no, UNREAD) for point in points}
