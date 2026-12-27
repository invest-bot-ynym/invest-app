"""貼り戻した回答を、保存する形にする（切り出し → 照合。作り直し③ 設計 7 章）。DB には触れない。"""

from src.ai.answer_check import (
    AnswerCheck,
    check_answer,
    check_thesis_answer,
    check_to_json,
)
from src.ai.answer_parser import parse_answer, readings_of
from src.ai.points import points_from_json
from src.ai.prompt import ANSWER_SECTION, THESIS_ANSWER_SECTION, facts_from_json
from src.ai.readings import ASPECT_WORDS, COMPARE_WORDS, readings_to_json
from src.ai.thesis_answer import draft_to_json, read_thesis
from src.storage.analysis_repo import (
    KIND_COMPARE,
    KIND_THESIS,
    AnswerDraft,
    StoredPrompt,
)

# 回答の切り出しの形の版（前の形の行は NULL）
FORMAT_VERSION = 2


# 引用の印・コードの囲み・目に見えない文字（BOM とゼロ幅の空白）
_WRAPPING_CHARS = "> `\t\ufeff\u200b"


def is_prompt_itself(raw_text: str, prompt: StoredPrompt) -> bool:
    """回答ではなく、AI へ渡す本文が貼られたか（コピーし忘れると、クリップボードに残っている）。

    1 行目が本文と同じか、本文にしか無い見出しの行があれば本文とみなす（途中から貼った・囲んで貼ったときも見つける）。
    """
    lines = [line.strip(_WRAPPING_CHARS) for line in raw_text.split("\n")]
    title = prompt.prompt_text.split("\n", 1)[0].strip()
    return lines[0] == title or ANSWER_SECTION in lines or THESIS_ANSWER_SECTION in lines


def _read_thesis_answer(
    raw_text: str, prompt: StoredPrompt
) -> tuple[AnswerDraft, AnswerCheck, str | None]:
    """仮説の下書き。`points_json` に下書きの 5 項目を入れる（読めなければ空の辞書）。"""
    parsed = read_thesis(raw_text)
    check = check_thesis_answer(
        raw_text,
        found_code=parsed.match_code,
        prompt_text=prompt.prompt_text,
        match_code=prompt.match_code or "",
        numbers={fact.no for fact in facts_from_json(prompt.facts_json)},
        skip=parsed.break_events,
        memo_text=parsed.cited_text,
    )
    draft = AnswerDraft(
        raw_text=raw_text,
        format_version=FORMAT_VERSION,
        gist=None if parsed.draft is None else parsed.draft.what_grows,
        points_json="{}" if parsed.draft is None else draft_to_json(parsed.draft),
        counter_view=None,
        unknowns=None,
        next_facts=None,
        check_json=check_to_json(check),
    )
    return draft, check, parsed.match_code


def read_answer(raw_text: str, prompt: StoredPrompt) -> tuple[AnswerDraft, AnswerCheck, str | None]:
    """（保存する形, 照合の結果, 回答に書かれた照合の印）。`raw_text` は `normalize_answer_text` を通したもの。"""
    if prompt.kind == KIND_THESIS:
        return _read_thesis_answer(raw_text, prompt)
    points = points_from_json(prompt.points_json)
    parsed = parse_answer(raw_text, COMPARE_WORDS if prompt.kind == KIND_COMPARE else ASPECT_WORDS)
    check = check_answer(
        raw_text,
        parsed,
        prompt_text=prompt.prompt_text,
        match_code=prompt.match_code or "",
        points=points,
        fact_numbers={fact.no for fact in facts_from_json(prompt.facts_json)},
    )
    draft = AnswerDraft(
        raw_text=raw_text,
        format_version=FORMAT_VERSION,
        gist=parsed.gist,
        points_json=readings_to_json(readings_of(parsed, points)),
        counter_view=parsed.counter_view,
        unknowns=parsed.unknowns,
        next_facts=parsed.next_facts,
        check_json=check_to_json(check),
    )
    return draft, check, parsed.match_code
