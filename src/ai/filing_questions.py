"""Gemini Notebook に聞く質問の文（作り直し③ 設計 10 章の表。純粋関数）。

⚠ 鍵は資料メモに保存して、後から文を引く。一度決めた鍵は変えない。
"""

import re
from dataclasses import dataclass

from src.analysis.segments import Segment

QUESTIONS_VERSION = 1

# どの質問にも付ける決まり（B 部の結果の文書 1 節で、Notebook が守ることを確かめた形）
_RULES = (
    "資料に書かれていることだけで答え、書かれていなければ『書かれていない』と答えてください。"
    "根拠にした資料の箇所を示してください。"
    "300 字以内で答えてください。"
)


@dataclass(frozen=True)
class FilingQuestion:
    key: str
    text: str


_REPORT_QUESTIONS: dict[Segment, tuple[FilingQuestion, ...]] = {
    Segment.MULTIBAGGER: (
        FilingQuestion("growth_sources", "この会社が売上を伸ばす源として挙げているものは何か"),
        FilingQuestion("growth_risks", "会社が挙げる、その伸びを妨げるリスクは何か"),
        FilingQuestion("margin_reason", "粗利益率が動いた理由を、会社はどう説明しているか"),
    ),
    Segment.CORE: (
        FilingQuestion("dividend_policy", "配当について、会社は方針をどう説明しているか"),
        FilingQuestion("dividend_cut_terms", "配当を減らす・止める条件として、会社が挙げているものは何か"),
        FilingQuestion("debt_maturity", "負債の返済の予定で、大きいものはあるか"),
    ),
    Segment.ROTATION: (
        FilingQuestion("guidance_change", "直近の決算で、会社が見通しを変えた数字は何か"),
        FilingQuestion("next_quarter", "会社が挙げる、次の四半期の売上を左右する要因は何か"),
    ),
}
# 8-K は枠を問わず同じ 1 問
_CURRENT_QUESTIONS = (
    FilingQuestion("event_summary", "この書類で、会社が発表したことは何か。数字と一緒に"),
)
_LABELS = {
    question.key: question.text
    for questions in (*_REPORT_QUESTIONS.values(), _CURRENT_QUESTIONS)
    for question in questions
}


def questions_for(segment: Segment, form: str) -> tuple[FilingQuestion, ...]:
    """その枠とその様式の書類に出す質問。知らない様式は空。"""
    if form in ("8-K", "8-K/A"):
        return _CURRENT_QUESTIONS
    if form in ("10-K", "10-Q"):
        return _REPORT_QUESTIONS[segment]
    return ()


def question_text(question: FilingQuestion) -> str:
    """Notebook に貼る文（問いと、決まりの 3 文）。"""
    return f"{question.text}。{_RULES}"


_URL_ONLY = re.compile(r"https?://\S+")


def is_not_an_answer(text: str) -> bool:
    """Notebook の答えではなく、この画面からコピーした質問か URL が貼られたか（答えをコピーし忘れたとき）。"""
    return _RULES in text or _URL_ONLY.fullmatch(text.strip()) is not None


def question_label(key: str) -> str | None:
    return _LABELS.get(key)
