"""仮説の下書きの回答の切り出しと、保存する形（作り直し③ 設計 7-1・11-2。純粋関数）。

中身の良し悪しは判断しない。見出しと照合の印の探し方は、持っている銘柄の回答（`answer_parser`）と同じ。
"""

import json
import re
from dataclasses import asdict, dataclass, fields

from src.ai.answer_check import AnswerCheck
from src.ai.answer_parser import (
    match_code_of,
    normalize_answer_text,
    section_body,
    sections_of,
)
from src.ai.memos import one_line
from src.domain.thesis import WHAT_GROWS_MAX, ThesisDraft

_WHAT = "何が伸びるか"
_BASIS = "その根拠"
_IN_NUMBERS = "数字への表れ方"
_UNKNOWNS = "資料から言えないこと"
_BREAK = "崩れたと分かる出来事"
_HEADINGS = (_WHAT, _BASIS, _IN_NUMBERS, _UNKNOWNS, _BREAK)
# 伸びる理由を言えないときに書かせる語（`thesis_prompt` の答え方にある）。これを仮説にはできない
NOT_ENOUGH = "資料が足りない"

# 行の先頭の箇条書きの記号。「-5%」のような負の数の符号は残す
_BULLET_RE = re.compile(r"^(?:[-*](?!\d)|・|\s)+")
# 「（M01）」「（資料メモ M01。未確認）」。採った文は、番号を振り直した別の本文に入るので外す。
# 番号の並びに上限を付けるのは、括弧の閉じない長い並びで遅くならないように
_REF_NOTE_RE = re.compile(
    r"[（(](?:資料メモ|事実)?\s*[FM]\d{2}(?:[・、,\s]+(?:資料メモ|事実)?\s*[FM]\d{2}){0,30}(?:[。、][^（）()]*)?[）)]"
)


@dataclass(frozen=True)
class ParsedThesis:
    """`cited_text` は資料メモの番号を拾う節（その根拠・数字への表れ方）の本文。"""

    match_code: str | None
    draft: ThesisDraft | None  # 「何が伸びるか」が無ければ None
    cited_text: str
    break_events: str


def read_thesis(raw_text: str) -> ParsedThesis:
    lines = normalize_answer_text(raw_text).split("\n")
    sections = sections_of(lines, _HEADINGS)
    body = {name: section_body(sections, name) or "" for name in _HEADINGS[1:]}
    plain = (
        _BULLET_RE.sub("", line.replace("**", "").strip()) for line in sections.get(_WHAT, ())
    )
    what_grows = _REF_NOTE_RE.sub("", one_line("\n".join(plain))).strip()
    draft = (
        ThesisDraft(what_grows, body[_BASIS], body[_IN_NUMBERS], body[_UNKNOWNS], body[_BREAK])
        if what_grows
        else None
    )
    return ParsedThesis(
        match_code=match_code_of(lines),
        draft=draft,
        cited_text=f"{body[_BASIS]}\n{body[_IN_NUMBERS]}",
        break_events=body[_BREAK],
    )


def parse_thesis_answer(raw_text: str) -> ThesisDraft | None:
    return read_thesis(raw_text).draft


def draft_to_json(draft: ThesisDraft) -> str:
    return json.dumps(asdict(draft), ensure_ascii=False)


def draft_from_json(text: str | None) -> ThesisDraft | None:
    """保存した下書き。無い・壊れているときは None（画面を止めない）。"""
    if not text:
        return None
    try:
        data = json.loads(text)
        values = {field.name: data[field.name] for field in fields(ThesisDraft)}
    except (ValueError, TypeError, KeyError, RecursionError):
        return None
    if not all(isinstance(value, str) for value in values.values()) or not values["what_grows"]:
        return None
    return ThesisDraft(**values)


def why_not_adoptable(
    draft: ThesisDraft | None, check: AnswerCheck | None, *, hits: tuple[str, ...]
) -> str | None:
    """この下書きを採れない理由（採れるなら None）。`hits` は買値・買った日と同じ数字と日付。"""
    if draft is None:
        return "「何が伸びるか」を読み取れませんでした。答えの形を変えずに、もう一度頼んでください"
    if NOT_ENOUGH in draft.what_grows:
        return f"「{NOT_ENOUGH}」という答えです。会社の資料を読んでメモを残してから、もう一度頼んでください"
    length = len(draft.what_grows)
    if length > WHAT_GROWS_MAX:
        return f"「何が伸びるか」が長すぎます（{WHAT_GROWS_MAX} 字まで。今は {length} 字）"
    if check is None:
        return "照合の結果を読めませんでした。もう一度貼ってください"
    if check.advice:
        words = "・".join(f"「{word}」" for word in dict.fromkeys(word for word, _ in check.advice))
        return f"行動の勧めらしい語があります（{words}）"
    if hits:
        found = "・".join(f"「{hit}」" for hit in hits)
        return f"自分の買値か買った日と同じ数字・日付があります（{found}）"
    return None
