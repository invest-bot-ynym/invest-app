"""3社の見立ての見比べ（純粋関数。DBにもテンプレートにも触れない）。

設計 `docs/specs/2026-09-25-4b-answers-design.md` B6・
`docs/specs/2026-09-25-phase4-ai-support-design.md` 1-2（「割れている」の確定文言）。
3社を1つの評価に畳まない（多数決・代表値を作らない。Global Constraints）。
"""

from collections.abc import Mapping, Sequence

from src.ai.services import AI_SERVICES
from src.domain.history import AnalysisEvaluation, ChangeKind

# 評価の良し悪しの順序（比較にだけ使う。UNKNOWN と None は比べない＝表に持たない）
EVALUATION_ORDER: dict[AnalysisEvaluation, int] = {
    AnalysisEvaluation.WORSENED: 0,
    AnalysisEvaluation.CAUTION: 1,
    AnalysisEvaluation.STEADY: 2,
    AnalysisEvaluation.GOOD: 3,
}

# 評価→記号つき表示（Phase4 設計 1-2）。`src/view/badge.py` の Status と同じ記号・語だが、
# ai 側から view を import しないためここに独立して持つ（view 側はこちらを使って一本化する）
EVALUATION_LABEL: dict[AnalysisEvaluation, str] = {
    AnalysisEvaluation.GOOD: "良好",
    AnalysisEvaluation.STEADY: "維持",
    AnalysisEvaluation.CAUTION: "注意",
    AnalysisEvaluation.WORSENED: "悪化",
    AnalysisEvaluation.UNKNOWN: "不明",
}

_EVALUATION_SYMBOL: dict[AnalysisEvaluation, str] = {
    AnalysisEvaluation.GOOD: "▲",
    AnalysisEvaluation.STEADY: "－",
    AnalysisEvaluation.CAUTION: "!",
    AnalysisEvaluation.WORSENED: "▼",
    AnalysisEvaluation.UNKNOWN: "?",
}


def evaluation_display(evaluation: AnalysisEvaluation) -> str:
    """評価→記号つき表示（例:「▲ 良好」）。"""
    return f"{_EVALUATION_SYMBOL[evaluation]} {EVALUATION_LABEL[evaluation]}"


def _missing_note(missing_labels: Sequence[str]) -> str:
    if not missing_labels:
        return ""
    return f"（{'・'.join(missing_labels)} は未貼付）"


def split_line(
    evaluations: Sequence[tuple[str, AnalysisEvaluation | None]],
    *,
    missing_labels: Sequence[str] = (),
) -> str:
    """「3社の見立て」の1行（Phase4 設計 1-2 の確定文言）。

    `evaluations` は貼られた社の (表示名, 評価) を AI_SERVICES の順で渡す（貼っていない社は
    渡さない。渡さなかった社は `missing_labels` で「（Gemini は未貼付）」の注記に使う）。
    `unknown` と `None`（読み取れなかった）は一致にも不一致にも数えない。
    """
    comparable = [
        (label, ev)
        for label, ev in evaluations
        if ev is not None and ev is not AnalysisEvaluation.UNKNOWN
    ]
    note = _missing_note(missing_labels)

    if not comparable:
        return "? 見立てなし"

    if len(comparable) == 1:
        _, evaluation = comparable[0]
        return f"－ 見立ては1社だけ（{evaluation_display(evaluation)}）{note}"

    first_evaluation = comparable[0][1]
    if all(ev == first_evaluation for _, ev in comparable):
        return f"－ {len(comparable)}社の見立ては一致（{evaluation_display(first_evaluation)}）{note}"

    parts = " ／ ".join(
        f"{label} {evaluation_display(ev) if ev is not None else evaluation_display(AnalysisEvaluation.UNKNOWN)}"
        for label, ev in evaluations
    )
    return f"! 見立てが割れています: {parts}{note}"


def change_between(
    previous: Mapping[str, AnalysisEvaluation | None] | None,
    current: Mapping[str, AnalysisEvaluation | None],
) -> tuple[ChangeKind, str]:
    """前回と今回の見立てを社ごとに比べる（設計 B6 の表）。

    キーは社の値（`claude` / `chatgpt` / `gemini`）。両方に評価（`unknown` と `None` を除く）
    がある社だけを比べる。変わった社の列挙は AI_SERVICES の順。
    """
    if previous is None:
        return ChangeKind.FIRST, "－ 初回"

    comparable: list[tuple[str, AnalysisEvaluation, AnalysisEvaluation]] = []
    for service in AI_SERVICES:
        previous_evaluation = previous.get(service.key)
        current_evaluation = current.get(service.key)
        if previous_evaluation is None or current_evaluation is None:
            continue
        if (
            previous_evaluation is AnalysisEvaluation.UNKNOWN
            or current_evaluation is AnalysisEvaluation.UNKNOWN
        ):
            continue
        comparable.append((service.label, previous_evaluation, current_evaluation))

    if not comparable:
        return ChangeKind.NO_DATA, "? データ不足"

    changed = [item for item in comparable if item[1] != item[2]]
    if not changed:
        return ChangeKind.SAME, "－ 前回と同じ"

    directions = [
        1 if EVALUATION_ORDER[curr] > EVALUATION_ORDER[prev] else -1
        for _, prev, curr in changed
    ]
    change_text = "、".join(
        f"{label}（{EVALUATION_LABEL[prev]}→{EVALUATION_LABEL[curr]}）"
        for label, prev, curr in changed
    )

    if all(direction > 0 for direction in directions):
        return ChangeKind.IMPROVED, f"▲ 変わった社: {change_text}"
    if all(direction < 0 for direction in directions):
        return ChangeKind.WORSENED, f"▼ 変わった社: {change_text}"
    return ChangeKind.MIXED, f"! 社によって逆向き: {change_text}"
