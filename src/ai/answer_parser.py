"""AIの回答本文の切り出し（純粋関数。DBにもテンプレートにも触れない）。

設計 `docs/specs/2026-09-25-4b-answers-design.md` B3。
AIの答えの中身を評価・要約しない（見立ての1語を5語と照合するだけ。Global Constraints）。
"""

import unicodedata
from dataclasses import dataclass

from src.domain.history import AnalysisEvaluation

ANSWER_MAX = 50_000

# 見出し行の判定に使う5つの見出し名（`src/ai/prompt.py` の OUTPUT_HEADINGS と対応。
# こちらは "## " を含まない名前だけで持つ。後ろに「（良好／…）」が付いていても startswith で拾う）
_HEADING_FIELDS: dict[str, str] = {
    "見立て": "evaluation",
    "30秒要約": "summary",
    "継続する側の根拠": "pros",
    "慎重になる側の根拠": "cons",
    "判断を変える条件": "conditions",
}

# 見出し行の先頭から取り除く文字（# は1〜6個・* ・空白。順序は問わない）
_HEADING_STRIP_CHARS = "#* \t"

# 見出し名の直後に来てよい文字。これ以外（「見立てが変わる…」の「が」等）が続く行は
# 地の文なので見出しにしない
_HEADING_TAIL_CHARS = "（(:：* \t　"

# 見立ての1語の前後から取り除く文字（空白・`*`・句読点）
_WORD_STRIP_CHARS = " \t*。、."

_WORD_TO_EVALUATION: dict[str, AnalysisEvaluation] = {
    "良好": AnalysisEvaluation.GOOD,
    "維持": AnalysisEvaluation.STEADY,
    "注意": AnalysisEvaluation.CAUTION,
    "悪化": AnalysisEvaluation.WORSENED,
    "不明": AnalysisEvaluation.UNKNOWN,
}


@dataclass(frozen=True)
class ParsedAnswer:
    """回答本文から切り出した5項目。切り出せなかった項目は None（原文は別に保存する）。"""

    evaluation: AnalysisEvaluation | None
    summary: str | None
    pros: str | None
    cons: str | None
    conditions: str | None


def normalize_answer_text(raw: str) -> str:
    """CRLF/CR を LF へ揃えて前後の空白を落とす。上限判定はこの後の `len()`（`_parse_reason` と同じ数え方）。"""
    return raw.replace("\r\n", "\n").replace("\r", "\n").strip()


def _heading_field(line: str) -> str | None:
    """見出し行なら5項目名のどれかを返す。見出し行でなければ None。"""
    remainder = line.lstrip(_HEADING_STRIP_CHARS)
    for name, field in _HEADING_FIELDS.items():
        if not remainder.startswith(name):
            continue
        rest = remainder[len(name):]
        if not rest or rest[0] in _HEADING_TAIL_CHARS:
            return field
    return None


def _strip_blank_lines(lines: list[str]) -> str:
    """前後の空行を落として1本の文字列にする。"""
    start = 0
    end = len(lines)
    while start < end and not lines[start].strip():
        start += 1
    while end > start and not lines[end - 1].strip():
        end -= 1
    return "\n".join(lines[start:end])


def _parse_evaluation_word(body: str | None) -> AnalysisEvaluation | None:
    """本文の最初の空でない行を5語と照合する。完全一致だけを評価にする（B3）。"""
    if not body:
        return None
    first_line = body.splitlines()[0]
    normalized = unicodedata.normalize("NFKC", first_line).strip(_WORD_STRIP_CHARS)
    return _WORD_TO_EVALUATION.get(normalized)


def parse_answer(raw_text: str) -> ParsedAnswer:
    """回答本文を5つの見出しで切り出す（設計 B3）。

    見出し行が1つも無ければ5項目とも None（原文だけ残す）。
    同じ見出しが2回出たら最初のものを採る（後続の出現は境界としてだけ使う）。
    """
    text = normalize_answer_text(raw_text)
    lines = text.split("\n")

    headings: list[tuple[int, str]] = []
    for index, line in enumerate(lines):
        field = _heading_field(line)
        if field is not None:
            headings.append((index, field))

    if not headings:
        return ParsedAnswer(evaluation=None, summary=None, pros=None, cons=None, conditions=None)

    bodies: dict[str, str] = {}
    for position, (line_index, field) in enumerate(headings):
        if field in bodies:
            continue
        end = headings[position + 1][0] if position + 1 < len(headings) else len(lines)
        bodies[field] = _strip_blank_lines(lines[line_index + 1 : end])

    return ParsedAnswer(
        evaluation=_parse_evaluation_word(bodies.get("evaluation")),
        summary=bodies.get("summary") or None,
        pros=bodies.get("pros") or None,
        cons=bodies.get("cons") or None,
        conditions=bodies.get("conditions") or None,
    )
