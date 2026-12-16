"""銘柄詳細「AI の見立て」節の表示データ（設計 `docs/specs/2026-09-25-4b-answers-design.md` B5）。

Python が確定した事実（保有・判定など）と AI の意見を同じ節に混ぜないため、
汎用の銘柄詳細・Rotation 詳細のどちらでも独立した1節として差し込む。
3社の見立ては1つに畳まず、社ごとに縦へ並べる（Global Constraints）。
切り出せなかった項目は「? 原文を見てください」で埋める（原文は details で必ず出す）。
"""

from collections.abc import Sequence
from dataclasses import dataclass

from src.ai.compare import EVALUATION_LABEL, split_line
from src.ai.services import AI_SERVICES
from src.domain.history import AnalysisEvaluation
from src.storage.analysis_repo import StoredAnswer, StoredPrompt
from src.view import format as fmt
from src.view.badge import Status, StatusBadge
from src.view.history import EVALUATION_STATUS

EMPTY_TEXT = "まだ AI の見立てはありません（AI に聞く ▸ から）"

# 切り出せなかった項目（設計 B5「切り出せなかった項目は `?` と `原文を見てください`」）
UNPARSED_LABEL = "原文を見てください"
UNPARSED_TEXT = f"? {UNPARSED_LABEL}"


@dataclass(frozen=True)
class AiOpinionView:
    """1社ぶんの見立て。未貼付は `pasted=False` で、他の欄はすべて空にする。"""

    label: str
    evaluation_badge: StatusBadge | None
    pasted: bool
    summary_text: str
    conditions_text: str
    pros_text: str
    cons_text: str
    raw_text: str


@dataclass(frozen=True)
class AiOpinionsView:
    """銘柄詳細「AI の見立て」節（設計 B5）。

    `empty_text` があるとき（回答が1件も無いとき）は他の欄をすべて空にする。
    """

    empty_text: str | None
    split_text: str | None
    meta_text: str | None
    opinions: tuple[AiOpinionView, ...]
    prompt_href: str


def _evaluation_badge(evaluation: str | None) -> StatusBadge:
    """回答は貼られているが「見立て」の1語が切り出せなかったときは `? 原文を見てください`。"""
    if evaluation is None:
        return StatusBadge(Status.MISSING, UNPARSED_LABEL)
    parsed = AnalysisEvaluation(evaluation)
    return StatusBadge(EVALUATION_STATUS[parsed], EVALUATION_LABEL[parsed])


def _opinion(label: str, answer: StoredAnswer | None) -> AiOpinionView:
    if answer is None:
        return AiOpinionView(
            label=label,
            evaluation_badge=None,
            pasted=False,
            summary_text="",
            conditions_text="",
            pros_text="",
            cons_text="",
            raw_text="",
        )
    return AiOpinionView(
        label=label,
        evaluation_badge=_evaluation_badge(answer.evaluation),
        pasted=True,
        summary_text=answer.summary or UNPARSED_TEXT,
        conditions_text=answer.conditions or UNPARSED_TEXT,
        pros_text=answer.pros or UNPARSED_TEXT,
        cons_text=answer.cons or UNPARSED_TEXT,
        raw_text=answer.raw_text,
    )


def _split_text(answer_by_service: dict[str, StoredAnswer]) -> str:
    """「3社の見立て」の1行（`src.ai.compare.split_line`。貼っていない社は missing_labels へ）。"""
    evaluations: list[tuple[str, AnalysisEvaluation | None]] = []
    missing_labels: list[str] = []
    for service in AI_SERVICES:
        answer = answer_by_service.get(service.key)
        if answer is None:
            missing_labels.append(service.label)
            continue
        evaluation = (
            AnalysisEvaluation(answer.evaluation) if answer.evaluation is not None else None
        )
        evaluations.append((service.label, evaluation))
    return split_line(evaluations, missing_labels=tuple(missing_labels))


def _meta_text(prompt: StoredPrompt, answers: Sequence[StoredAnswer]) -> str:
    latest_pasted_at = max(answer.pasted_at for answer in answers)
    return f"基準日: {fmt.ymd(prompt.basis_date)} ／ 最後に貼った日時: {fmt.ymd_hm(latest_pasted_at)}"


def build_ai_opinions(
    prompt: StoredPrompt | None, answers: Sequence[StoredAnswer], *, ticker: str
) -> AiOpinionsView:
    """銘柄詳細「AI の見立て」節を組み立てる（DB もテンプレートも触らない純粋関数）。

    `prompt` が `None` か `answers` が空なら、まだ回答が1件も無いということなので
    `empty_text` だけを持ち他の欄はすべて空にする。`opinions` は `AI_SERVICES` の
    3社ぶんを常に並べる（未貼付の社も含む）。
    """
    prompt_href = f"/holdings/{ticker}/prompt"
    if prompt is None or not answers:
        return AiOpinionsView(
            empty_text=EMPTY_TEXT,
            split_text=None,
            meta_text=None,
            opinions=(),
            prompt_href=prompt_href,
        )

    answer_by_service = {answer.ai_service: answer for answer in answers}
    opinions = tuple(
        _opinion(service.label, answer_by_service.get(service.key)) for service in AI_SERVICES
    )

    return AiOpinionsView(
        empty_text=None,
        split_text=_split_text(answer_by_service),
        meta_text=_meta_text(prompt, answers),
        opinions=opinions,
        prompt_href=prompt_href,
    )
