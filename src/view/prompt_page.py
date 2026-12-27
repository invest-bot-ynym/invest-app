"""プロンプトの画面の組み立て（作り直し③ 設計 9 章）。

持っている銘柄と候補の本文（`/holdings/{ticker}/prompt`）・仮説の下書きの本文（`…/thesis/prompt`）・
2 銘柄の比べの本文（`…/compare/{other}/prompt`）を、題・戻る先・読み取りの状態の文を変えて同じ画面で出す。
DB もテンプレートも触らない純粋関数。本文は組み立て済みの文字列を受け取るだけ。
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from src.ai.answer_check import check_from_json, notices
from src.ai.points import Point, points_from_json
from src.ai.readings import compare_points, headline, readings_from_json
from src.ai.services import AI_SERVICES, ServiceLink
from src.ai.thesis_answer import draft_from_json
from src.domain.labels import REGISTERED_TEXT, compare_title
from src.storage.analysis_repo import (
    KIND_COMPARE,
    KIND_THESIS,
    StoredAnswer,
    StoredPrompt,
)
from src.view import format as fmt
from src.view.nav import build_nav
from src.view.sections import NavItem

READING_TITLE = "AI に聞く"
THESIS_TITLE = "仮説の下書きを頼む"
TOO_LONG_TEXT = "本文が長すぎて作れません"
EMPTY_ERROR = "答えを貼ってください"
PROMPT_PASTED_ERROR = (
    "AI へ渡す本文が貼られています。AI の回答をコピーしてから、もう一度貼ってください"
)
WRONG_CODE_TEXT = (
    "別の本文への回答のようです（照合の印が違います）。この銘柄の回答として保存しますか"
)


# ---- 画面の経路 ----


def compare_path(held: str, other: str) -> str:
    """今の銘柄（A）と候補（B）の比べの画面。"""
    return f"/holdings/{held}/compare/{other}"


def prompt_path(ticker: str, kind: str, other: str | None = None) -> str:
    """その種類の本文の画面。`other` は比べる相手（`compare` だけ）。"""
    if kind == KIND_THESIS:
        return f"/holdings/{ticker}/thesis/prompt"
    if kind == KIND_COMPARE and other is not None:
        return f"{compare_path(ticker, other)}/prompt"
    return f"/holdings/{ticker}/prompt"


@dataclass(frozen=True)
class ServiceLinkView:
    """`url` が実際に開く href（ChatGPT はアプリを名指しする intent の URL）。"""

    button_text: str
    url: str
    fallback_url: str | None = None
    fallback_text: str | None = None


@dataclass(frozen=True)
class ConfirmView:
    """保存の前に聞くこと。`other_action` があれば、印の合う前の本文へ保存するボタンを出す。"""

    text: str
    other_action: str | None = None
    other_text: str | None = None


@dataclass(frozen=True)
class AnswerFormView:
    """1 社ぶんの貼り戻しの欄。`raw_text` は保存済みの原文か、保存しなかったときの入力。"""

    service: str
    label: str
    action: str
    raw_text: str
    status_text: str | None
    notices: tuple[str, ...]
    error_text: str | None
    confirm: ConfirmView | None


@dataclass(frozen=True)
class PromptStop:
    """本文を作らなかった理由 1 つ。`href` と `link_text` は、直せば作れるときの行き先。"""

    text: str
    href: str | None = None
    link_text: str | None = None


@dataclass(frozen=True)
class PromptPageView:
    """`prompt_text` が None なら本文を作れなかった（`stops` に理由）。

    `ticker` は見出しに出す名前（比べでは「A と B」）。`drafts_href` は仮説の下書きの本文だけが持つ。
    `registered_text` は、候補に登録してこの画面へ移ったときだけ。
    """

    ticker: str
    name: str
    nav: tuple[NavItem, ...]
    title: str
    basis_date_text: str | None
    prompt_text: str | None
    stops: tuple[PromptStop, ...]
    services: tuple[ServiceLinkView, ...]
    back_href: str
    back_text: str
    drafts_href: str | None
    answers: tuple[AnswerFormView, ...]
    headline: str | None  # 貼った社の見比べの 1 行。1 社も貼っていなければ None
    registered_text: str | None = None


@dataclass(frozen=True)
class RejectedAnswer:
    """保存しなかった回答。`error_text` と `confirm` のどちらか 1 つを持つ。"""

    service: str
    raw_text: str
    error_text: str | None = None
    confirm: ConfirmView | None = None


def too_many_text(limit: int) -> str:
    return f"{limit} 文字以内で貼ってください"


def same_answer_text(other: str, label: str) -> str:
    return f"{other} に貼った回答と同じ文です。{label} の回答をコピーし直したか確かめてください"


def answer_action(ticker: str, prompt_id: int, service: str) -> str:
    return f"/holdings/{ticker}/prompt/{prompt_id}/answers/{service}"


def earlier_prompt_confirm(ticker: str, earlier: StoredPrompt, service: str) -> ConfirmView:
    """印の合う別の本文へ保存するかを聞く。比べの本文では、どの相手との比べかも書く。"""
    day = fmt.ymd(earlier.basis_date)
    pair = "" if earlier.counter_symbol is None else f"（{earlier.counter_symbol} との比べ）"
    return ConfirmView(
        text=f"この回答は、基準日 {day} の本文{pair}への回答です（照合の印が合います）",
        other_action=answer_action(ticker, earlier.id, service),
        other_text=f"{day} の本文{pair}の回答として保存する",
    )


def _service_link_view(link: ServiceLink) -> ServiceLinkView:
    button_text = f"{link.label} を開く ↗"
    if link.intent_url is not None:
        return ServiceLinkView(
            button_text=button_text,
            url=link.intent_url,
            fallback_url=link.url,
            fallback_text="ブラウザで開く",
        )
    return ServiceLinkView(button_text=button_text, url=link.url)


def _status_text(answer: StoredAnswer, points: Sequence[Point]) -> str:
    readings = readings_from_json(answer.points_json)
    read = sum(readings[p.key].direction is not None for p in points if p.key in readings)
    pasted = fmt.ymd_hm(answer.pasted_at)
    if not read:
        return f"? 論点の読みを読み取れませんでした（原文は保存済み・{pasted}）"
    return f"✓ 保存済み（読めた論点 {read}／{len(points)}・{pasted}）"


def _thesis_status_text(answer: StoredAnswer) -> str:
    pasted = fmt.ymd_hm(answer.pasted_at)
    if draft_from_json(answer.points_json) is None:
        return f"? 「何が伸びるか」を読み取れませんでした（原文は保存済み・{pasted}）"
    return f"✓ 保存済み（下書きを読み取れました・{pasted}）"


def _answer_form(
    ticker: str,
    prompt_id: int,
    kind: str,
    points: Sequence[Point],
    service: str,
    label: str,
    answer: StoredAnswer | None,
    rejected: RejectedAnswer | None,
) -> AnswerFormView:
    check = None if answer is None else check_from_json(answer.check_json)
    raw_text = "" if answer is None else answer.raw_text
    status_text = None
    if answer is not None:
        status_text = (
            _thesis_status_text(answer) if kind == KIND_THESIS else _status_text(answer, points)
        )
    return AnswerFormView(
        service=service,
        label=label,
        action=answer_action(ticker, prompt_id, service),
        raw_text=raw_text if rejected is None else rejected.raw_text,
        status_text=status_text,
        notices=() if check is None else notices(check, {p.key: p.label for p in points}),
        error_text=None if rejected is None else rejected.error_text,
        confirm=None if rejected is None else rejected.confirm,
    )


def _headline(answers: Mapping[str, StoredAnswer], points: Sequence[Point]) -> str | None:
    if not answers:
        return None
    compared = compare_points(
        points, {key: readings_from_json(answer.points_json) for key, answer in answers.items()}
    )
    return headline(compared, [s.label for s in AI_SERVICES if s.key in answers])


def _back(ticker: str, kind: str, other: str | None) -> tuple[str, str]:
    """（戻る先, その文）。"""
    if kind == KIND_THESIS:
        return f"/holdings/{ticker}/thesis", "仮説の画面へ戻る"
    if kind == KIND_COMPARE and other is not None:
        return compare_path(ticker, other), "比べの画面へ戻る"
    return f"/holdings/{ticker}", "銘柄詳細へ戻る"


def build_prompt_page(
    *,
    ticker: str,
    name: str,
    current_path: str,
    links: Sequence[ServiceLink],
    prompt: StoredPrompt | None,
    kind: str,
    other: str | None = None,
    answers: Sequence[StoredAnswer] = (),
    rejected: RejectedAnswer | None = None,
    stops: tuple[PromptStop, ...] = (),
    registered: bool = False,
) -> PromptPageView:
    """`prompt` が None なら本文を作れなかった画面（`stops` が空なら、長すぎたとき）。

    `other` は比べる相手の銘柄（`kind` が `compare` のときだけ）。
    """
    thesis = kind == KIND_THESIS
    points = () if prompt is None else points_from_json(prompt.points_json)
    by_service = {answer.ai_service: answer for answer in answers}
    forms: tuple[AnswerFormView, ...] = ()
    if prompt is not None:
        forms = tuple(
            _answer_form(
                ticker,
                prompt.id,
                kind,
                points,
                service.key,
                service.label,
                by_service.get(service.key),
                rejected if rejected is not None and rejected.service == service.key else None,
            )
            for service in AI_SERVICES
        )
    back_href, back_text = _back(ticker, kind, other)
    return PromptPageView(
        ticker=ticker if other is None else compare_title(ticker, other),
        name=name if other is None else f"A＝{ticker}・B＝{other}",
        nav=build_nav(current_path),
        title=THESIS_TITLE if thesis else READING_TITLE,
        basis_date_text=None if prompt is None else fmt.ymd(prompt.basis_date),
        prompt_text=None if prompt is None else prompt.prompt_text,
        stops=(stops or (PromptStop(TOO_LONG_TEXT),)) if prompt is None else (),
        services=tuple(_service_link_view(link) for link in links),
        back_href=back_href,
        back_text=back_text,
        drafts_href=f"{back_href}#drafts" if thesis else None,
        answers=forms,
        # 仮説の下書きは、社どうしを比べない
        headline=None if thesis else _headline(by_service, points),
        registered_text=REGISTERED_TEXT if registered else None,
    )
