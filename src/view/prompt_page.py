"""プロンプト画面 `/holdings/{ticker}/prompt` の組み立て（4a Task 6・4b Task 4）。

`PromptFacts` を、テンプレートがそのまま埋め込める形に組み立てるだけの純粋関数。
本文の組み立ては `src.ai.prompt.build_regular_prompt` に任せる（GET の呼び出し側が
組み立てるか保存済みの本文を使うかを選ぶので、ここでは本文を文字列で受け取るだけ）。
回答の貼り戻し欄（B4）・見立ての見比べ（B6）もここで組み立てる。DB もテンプレートも
触らない（呼び出し側が `StoredAnswer` を渡す）。
"""

from dataclasses import dataclass

from src.ai.compare import evaluation_display, split_line
from src.ai.prompt import FactSection, PromptFacts
from src.ai.services import AI_SERVICES, ServiceLink, resolve_links
from src.domain.history import AnalysisEvaluation
from src.storage.analysis_repo import StoredAnswer
from src.view import format as fmt
from src.view.nav import build_nav
from src.view.sections import NavItem


@dataclass(frozen=True)
class ServiceLinkView:
    """外部AIサービスへのリンク1件（画面表示用）。

    `url` が実際に開く href（ChatGPT は intent URL、Gem を設定した Gemini はアプリの
    通常画面）。`fallback_url` はボタンの下に添える通常リンク先で、ChatGPT と
    Gem を設定した Gemini だけ持つ（B8）。
    """

    button_text: str
    url: str
    fallback_url: str | None = None
    fallback_text: str | None = None


@dataclass(frozen=True)
class AnswerFormView:
    """「答えを貼る」節の1社ぶん（B4）。

    `raw_text` は保存済みならその原文、POST が 400 で戻ってきた社は入力保持の
    ためその値。`status_text` は保存済みのときだけ（`? 見立てを読み取れません
    でした（原文は保存済み）` を含む）。`error_text` は検証 NG の社だけ。
    """

    service: str
    label: str
    action: str
    raw_text: str
    status_text: str | None
    error_text: str | None


@dataclass(frozen=True)
class PromptPageView:
    """プロンプト画面の表示モデル。"""

    ticker: str
    name: str
    nav: tuple[NavItem, ...]
    basis_date_text: str
    prompt_text: str
    services: tuple[ServiceLinkView, ...]
    fact_sources: tuple[str, ...]  # 「載せている事実の一覧」（節の title と as_of。保存済み表示では空）
    detail_href: str  # "/holdings/{ticker}"
    prompt_id: int
    answers: tuple[AnswerFormView, ...]
    split_text: str | None  # 「3社の見立て」の1行。1社も貼られていなければ None


def _fact_source_text(section: FactSection) -> str:
    """節の title と、最初に見つかった as_of を「title（as_of）」にする。

    as_of が1つも無い節（財務（FY）など。K1 と同じく行ごとに持たない）は
    title だけを出す。
    """
    as_of = next((line.as_of for line in section.lines if line.as_of is not None), None)
    if as_of is None:
        return section.title
    return f"{section.title}（{as_of}）"


def fact_sources_for(facts: PromptFacts) -> tuple[str, ...]:
    """「載せている事実の一覧」。本文を組み立て直すとき（`?prompt=` 無し）だけ呼ぶ。

    保存済みの本文を出すとき（B4）は本文を組み立て直さないので、
    呼び出し側はこれを使わず空タプルを渡す。
    """
    return tuple(_fact_source_text(section) for section in facts.sections)


def _service_link_view(link: ServiceLink) -> ServiceLinkView:
    if link.app_url is not None:
        # Gem を設定した Gemini: ボタンはアプリの通常画面（Gem には入らないので
        # 「（プロジェクト）」を付けない）、下の「Gem をブラウザで開く」が設定した URL
        return ServiceLinkView(
            button_text=f"{link.label} を開く ↗",
            url=link.app_url,
            fallback_url=link.url,
            fallback_text="Gem をブラウザで開く",
        )
    suffix = "（プロジェクト）" if link.is_custom else ""
    button_text = f"{link.label}{suffix} を開く ↗"
    if link.intent_url is not None:
        # ChatGPT: ボタンは intent URL、下の「ブラウザで開く」が通常の URL
        return ServiceLinkView(
            button_text=button_text,
            url=link.intent_url,
            fallback_url=link.url,
            fallback_text="ブラウザで開く",
        )
    return ServiceLinkView(button_text=button_text, url=link.url)


def _answer_status_text(answer: StoredAnswer | None) -> str | None:
    """保存済みの状態1行（B4）。未保存なら None（節に何も出さない）。"""
    if answer is None:
        return None
    if answer.evaluation is None:
        return "? 見立てを読み取れませんでした（原文は保存済み）"
    evaluation = AnalysisEvaluation(answer.evaluation)
    return f"✓ 保存済み（見立て: {evaluation_display(evaluation)}・{fmt.ymd_hm(answer.pasted_at)}）"


def build_answer_forms(
    ticker: str,
    prompt_id: int,
    answers: tuple[StoredAnswer, ...],
    *,
    override_service: str | None = None,
    override_raw_text: str = "",
    error_service: str | None = None,
    error_text: str | None = None,
) -> tuple[AnswerFormView, ...]:
    """3社ぶんのフォーム（B4）。AI_SERVICES の順。

    `override_service` / `override_raw_text` は POST が 400 で戻ったときの入力保持用
    （その社だけ保存済みの原文ではなく送られてきた値を出す）。`error_service` /
    `error_text` も同じく、その社の欄の下にだけ理由を出す。
    """
    by_service = {answer.ai_service: answer for answer in answers}
    forms = []
    for service in AI_SERVICES:
        answer = by_service.get(service.key)
        is_override = service.key == override_service
        raw_text = override_raw_text if is_override else (answer.raw_text if answer else "")
        forms.append(
            AnswerFormView(
                service=service.key,
                label=service.label,
                action=f"/holdings/{ticker}/prompt/{prompt_id}/answers/{service.key}",
                raw_text=raw_text,
                status_text=_answer_status_text(answer),
                error_text=error_text if service.key == error_service else None,
            )
        )
    return tuple(forms)


def build_split_text(answers: tuple[StoredAnswer, ...]) -> str | None:
    """「3社の見立て」の1行（B4・B6。`split_line` を貼られた社だけで呼ぶ）。

    1社も貼られていなければ None（節の先頭に出さない）。
    """
    if not answers:
        return None
    by_service = {answer.ai_service: answer for answer in answers}
    evaluations: list[tuple[str, AnalysisEvaluation | None]] = []
    missing_labels: list[str] = []
    for service in AI_SERVICES:
        answer = by_service.get(service.key)
        if answer is None:
            missing_labels.append(service.label)
            continue
        evaluation = AnalysisEvaluation(answer.evaluation) if answer.evaluation is not None else None
        evaluations.append((service.label, evaluation))
    return split_line(evaluations, missing_labels=tuple(missing_labels))


def build_prompt_page(
    *,
    ticker: str,
    name: str,
    basis_date_text: str,
    prompt_text: str,
    fact_sources: tuple[str, ...],
    current_path: str,
    prompt_id: int,
    answers: tuple[AnswerFormView, ...],
    split_text: str | None,
    links: tuple[ServiceLink, ...] | None = None,
) -> PromptPageView:
    """プロンプト画面の表示モデルを組み立てる（DB もテンプレートも触らない純粋関数）。

    本文・基準日・事実の出所一覧は呼び出し側が用意する（4b B1: `?prompt=` が無ければ
    組み立てた本文、在れば保存済みの本文を組み立て直さずそのまま渡す）。
    `links` は `resolve_links(load_ai_links(session))`（呼び出し側が用意する）。
    省略時は既定の3社（設定の上書きなし）。
    """
    resolved = links if links is not None else resolve_links({})
    return PromptPageView(
        ticker=ticker,
        name=name,
        nav=build_nav(current_path),
        basis_date_text=basis_date_text,
        prompt_text=prompt_text,
        services=tuple(_service_link_view(link) for link in resolved),
        fact_sources=fact_sources,
        detail_href=f"/holdings/{ticker}",
        prompt_id=prompt_id,
        answers=answers,
        split_text=split_text,
    )
