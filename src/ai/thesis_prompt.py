"""仮説の下書きを 3 社に頼む本文（作り直し③ 設計 5-1・11-2。純粋関数）。

題の行・決まり・事実の行・照合の印の作り方は、持っている銘柄の本文（`src/ai/prompt.py`）と同じ部品を使う。
上限を超えるときは、年度ごとの値を古い期から落とし、次に古いほうの資料メモを落とす。それでも超えれば作らない。
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from src.ai.memos import MemoText, number_memos
from src.ai.prompt import (
    FACTS_SECTION,
    PROMPT_LIMIT,
    THESIS_ANSWER_SECTION,
    BuiltPrompt,
    Fact,
    NumberedFact,
    PromptTooLongError,
    answer_lead,
    fact_line,
    head_lines,
    numbered,
    sealed,
    segment_line,
    shrink_steps,
)
from src.analysis.segments import Segment

_RULE = "- 事実と資料メモに無いことを、伸びる理由に書かない"
_WATCH_LEAD = "- この会社の「何が伸びるか」を 1 つ決めて、次の数字で見張ります（会社全体の数字。決まりの値は仮です）"
_NO_WATCH = "- 見張れる数字がまだありません"
_NO_MEMO = "- 資料メモはありません"

_ANSWER_HEADINGS = """## 何が伸びるか
2 文以内。この会社の売上が、これから何によって伸びる見込みか。1 つに絞る。番号（F01・M01 など）はここに書かず、次の見出しに書く。事実と資料メモから言えなければ「資料が足りない」と書く。

## その根拠
箇条書き。事実か資料メモの番号（F01・M01 など）と、そこから言えることを 1 文ずつ。

## 数字への表れ方
その伸びが、会社全体の売上の伸びと粗利益率にどう表れるはずか。表れにくい部分も書く。

## 資料から言えないこと
箇条書き。

## 崩れたと分かる出来事
箇条書きで 3 つまで。会社の発表や決算の説明で、何が起きたらこの見込みが崩れたと分かるか。上の「崩れの条件」の数字は書かない（依頼者の側で見張る）。"""


@dataclass(frozen=True)
class ThesisSource:
    """仮説の下書きの本文の材料。`memos` は新しい順。`basis_period_end` は本文の行に残すだけ。"""

    ticker: str
    name: str
    basis_date: date
    watch_lines: tuple[str, ...]
    facts: tuple[Fact, ...]
    memos: tuple[MemoText, ...]
    notes: tuple[str, ...] = ()
    basis_period_end: date | None = None


def _text(
    source: ThesisSource,
    facts: Sequence[NumberedFact],
    memos: Sequence[NumberedFact],
    notes: Sequence[str],
    code: str,
) -> str:
    memo_lines = [fact_line(memo) for memo in memos]
    if not source.memos:
        memo_lines = [_NO_MEMO]
    parts = [
        *head_lines(f"{source.ticker} {source.name} の仮説の下書き", source.basis_date, code),
        _RULE,
        "",
        "## 1. 枠と見張る数字",
        # 仮説は multibagger のためのもの（rotation の保有で頼むときも同じ）
        segment_line(Segment.MULTIBAGGER),
        _WATCH_LEAD,
        *([f"- {line}" for line in source.watch_lines] or [_NO_WATCH]),
        "",
        FACTS_SECTION,
        *(fact_line(fact) for fact in facts),
        *memo_lines,
        *(f"- {note}" for note in notes),
        "",
        THESIS_ANSWER_SECTION,
        answer_lead(code),
        "",
        _ANSWER_HEADINGS,
    ]
    return "\n".join(parts) + "\n"


def build_thesis_prompt(source: ThesisSource, *, limit: int = PROMPT_LIMIT) -> BuiltPrompt:
    """仮説の下書きの本文を組む。上限に収まらなければ `PromptTooLongError`。

    `facts` には資料メモの行（M01…）も入れる。論点は無い。
    """
    keys = {fact.key for fact in source.facts}
    longest = max((len(f.periods) for f in source.facts), default=0)
    all_memos = number_memos(source.memos)
    for periods, count, extra in shrink_steps(longest, len(all_memos)):
        facts = numbered(source.facts, keys, periods)
        memos = all_memos[:count]
        notes = (*source.notes, *extra)
        text, code = sealed(lambda code: _text(source, facts, memos, notes, code))
        if len(text) <= limit:
            return BuiltPrompt(text=text, match_code=code, facts=(*facts, *memos), points=())
    raise PromptTooLongError(f"本文が {limit} 字に収まりません")
