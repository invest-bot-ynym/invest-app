"""資料メモ（書類を別の AI に読ませた答え）を、本文の行にする（作り直し③ 設計 5-1。純粋関数）。"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from src.ai.points import NumberedFact
from src.view import format as fmt


@dataclass(frozen=True)
class MemoText:
    form: str  # 書類の様式（10-K など）
    filed: date
    question: str
    text: str


def one_line(text: str) -> str:
    """改行を空白 1 つにする（本文の行の形を崩さない）。"""
    return " ".join(line.strip() for line in text.splitlines() if line.strip())


def number_memos(memos: Sequence[MemoText]) -> tuple[NumberedFact, ...]:
    """渡された順（新しい順）に M01・M02 の番号を振る。"""
    return tuple(
        NumberedFact(
            no=f"M{index:02d}",
            key=f"memo_{index}",
            name=(
                f"資料メモ（{memo.form} {fmt.ymd(memo.filed)} 提出。問い「{memo.question}」。"
                "別の AI が資料から拾ったもので、依頼者の側では確かめていない）"
            ),
            value=one_line(memo.text),
            as_of=None,
        )
        for index, memo in enumerate(memos, start=1)
    )
