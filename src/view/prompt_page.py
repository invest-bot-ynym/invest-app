"""「AI 解説」の画面（本文と回答）の組み立て（作り直し③ 設計 9 章。形は作り直し④の部品の設計 3-6）。

持っている銘柄と候補の本文（`/holdings/{ticker}/prompt`）・仮説の下書きの本文（`…/thesis/prompt`）・
2 銘柄の比べの本文（`…/compare/{other}/prompt`）を、題・戻る先・読み取りの状態の文を変えて同じ画面で出す。
主役は 3 社の区画、下は 3 つの手順（コピー → AI に貼る → 答えを保存）。
DB もテンプレートも触らない純粋関数。本文は組み立て済みの文字列を受け取るだけ。
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime

from src.ai.answer_check import check_from_json, notices
from src.ai.points import Point, points_from_json
from src.ai.readings import compare_points, headline, readings_from_json
from src.ai.services import AI_SERVICES, ServiceLink
from src.ai.thesis_answer import draft_from_json
from src.domain.clock import JST
from src.domain.gauge import Cell
from src.domain.labels import REGISTERED_TEXT, compare_title
from src.storage.analysis_repo import (
    KIND_COMPARE,
    KIND_THESIS,
    StoredAnswer,
    StoredPrompt,
)
from src.view import format as fmt
from src.view.hero import HeroLine, HeroView, count_gauge
from src.view.nav import ASK_LABEL, FrameView, Tab

READING_TITLE = ASK_LABEL
THESIS_TITLE = "仮説の下書き"
TOO_LONG_TEXT = "AI に渡す文が長すぎて作れません"
EMPTY_ERROR = "答えを貼ってください"
PROMPT_PASTED_ERROR = (
    "AI に渡す文が貼られています。AI の答えをコピーして、もう一度貼ってください"
)
WRONG_CODE_TEXT = (
    "別の文への答えのようです（照合の印が違います）。この銘柄の答えとして保存しますか"
)

_TEMPORARY_NOTE = "ChatGPT は、記憶を使わない一時チャットで使います"
_FEEDBACK_NOTES = (
    "答えの「良い・悪い」ボタンは押さないでください",
    "押すと、会話が学習に使われることがあります",
)


# ---- 日付の書き方 ----


def today_jst() -> date:
    return datetime.now(JST).date()


def when_text(value: datetime, *, today: date) -> str:
    """12月1日 18:00。今年でなければ年を付ける。naive な値は UTC とみなす。"""
    aware = value if value.utcoffset() is not None else value.replace(tzinfo=UTC)
    local = aware.astimezone(JST)
    year = "" if local.year == today.year else f"{local.year}年"
    return f"{year}{fmt.month_day(local.date())} {local:%H:%M}"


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
    """`url` が実際に開く href（ChatGPT はアプリを名指しする intent の URL）。`note` は行の右端の語。"""

    key: str
    label: str
    url: str
    is_saved: bool
    note: str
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
    """1 社ぶんの貼り戻しの欄。`raw_text` は保存済みの原文か、保存しなかったときの入力。

    `is_chosen` は、開いた時に選んでおく社。
    """

    service: str
    label: str
    action: str
    button_text: str
    raw_text: str
    status_text: str | None
    notices: tuple[str, ...]
    error_text: str | None
    confirm: ConfirmView | None
    is_chosen: bool


@dataclass(frozen=True)
class PromptStop:
    """本文を作らなかった理由 1 つ。`href` と `link_text` は、直せば作れるときの行き先。

    `remedy` は理由の下の補足、`link_line` は行き先の板の 2 行目。
    """

    text: str
    href: str | None = None
    link_text: str | None = None
    remedy: str | None = None
    link_line: str = ""
    icon: str = "file"


@dataclass(frozen=True)
class PromptPageView:
    """`prompt_text` が None なら本文を作れなかった（`stops` に理由）。

    `ticker` は見出しに出す名前（比べでは「A と B」）。`drafts_href` は仮説の下書きの本文だけが持つ。
    `registered_text` は、候補に登録してこの画面へ移ったときだけ。`step` は、いまの手順（1 か 3）。
    """

    ticker: str
    frame: FrameView
    title: str
    hero: HeroView
    step: int
    char_text: str
    prompt_text: str | None
    stops: tuple[PromptStop, ...]
    services: tuple[ServiceLinkView, ...]
    feedback_notes: tuple[str, ...]
    saved_names: str | None
    drafts_href: str | None
    answers: tuple[AnswerFormView, ...]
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
    return f"{other} と同じ答えです。{label} の答えをコピーし直したか確かめてください"


def answer_action(ticker: str, prompt_id: int, service: str) -> str:
    return f"/holdings/{ticker}/prompt/{prompt_id}/answers/{service}"


def earlier_prompt_confirm(
    ticker: str, earlier: StoredPrompt, service: str, *, today: date | None = None
) -> ConfirmView:
    """印の合う別の本文へ保存するかを聞く。比べの本文では、どの相手との比べかも書く。"""
    day = fmt.day_label(earlier.basis_date, today=today or today_jst())
    pair = "" if earlier.counter_symbol is None else f"（{earlier.counter_symbol} との比較）"
    return ConfirmView(
        text=f"これは{day}の文{pair}への答えです（照合の印が合います）",
        other_action=answer_action(ticker, earlier.id, service),
        other_text=f"{day}の文{pair}の答えとして保存する",
    )


def _is_temporary(link: ServiceLink) -> bool:
    """ChatGPT をふつうのチャットで開くとき。専用のプロジェクトは、記憶をその中だけにしてある。"""
    return link.key == "chatgpt" and not link.is_project


def _service_link_view(link: ServiceLink, is_saved: bool) -> ServiceLinkView:
    place = "プロジェクト" if link.is_project else "一時チャット" if _is_temporary(link) else ""
    note = "保存済み" if is_saved else place
    if link.intent_url is not None:
        return ServiceLinkView(
            link.key,
            link.label,
            link.intent_url,
            is_saved,
            note,
            fallback_url=link.url,
            fallback_text="ブラウザで開く",
        )
    return ServiceLinkView(link.key, link.label, link.url, is_saved, note)


def _read_count(answer: StoredAnswer, points: Sequence[Point]) -> int:
    readings = readings_from_json(answer.points_json)
    return sum(readings[p.key].direction is not None for p in points if p.key in readings)


def _status_text(answer: StoredAnswer, points: Sequence[Point], today: date) -> str:
    read = _read_count(answer, points)
    pasted = when_text(answer.pasted_at, today=today)
    if not read:
        return f"? 読み取れませんでした（原文は保存済み・{pasted}）"
    return f"✓ {pasted} に保存（論点 {read}／{len(points)}）"


def _thesis_status_text(answer: StoredAnswer, today: date) -> str:
    pasted = when_text(answer.pasted_at, today=today)
    if draft_from_json(answer.points_json) is None:
        return f"? 読み取れませんでした（原文は保存済み・{pasted}）"
    return f"✓ {pasted} に保存（下書きあり）"


def _cell(answer: StoredAnswer | None, kind: str, points: Sequence[Point]) -> Cell:
    """区画: 読めた答え＝光る、読み取れない答え＝曇る、まだ＝消える。"""
    if answer is None:
        return Cell.OFF
    if kind == KIND_THESIS:
        readable = draft_from_json(answer.points_json) is not None
    else:
        readable = _read_count(answer, points) > 0
    return Cell.CLEAR if readable else Cell.WAIT


def _answer_form(
    ticker: str,
    prompt_id: int,
    kind: str,
    points: Sequence[Point],
    service: str,
    label: str,
    answer: StoredAnswer | None,
    rejected: RejectedAnswer | None,
    *,
    is_chosen: bool,
    today: date,
) -> AnswerFormView:
    check = None if answer is None else check_from_json(answer.check_json)
    raw_text = "" if answer is None else answer.raw_text
    status_text = None
    if answer is not None:
        status_text = (
            _thesis_status_text(answer, today)
            if kind == KIND_THESIS
            else _status_text(answer, points, today)
        )
    return AnswerFormView(
        service=service,
        label=label,
        action=answer_action(ticker, prompt_id, service),
        button_text=f"{label} の答えを保存する",
        raw_text=raw_text if rejected is None else rejected.raw_text,
        status_text=status_text,
        notices=() if check is None else notices(check, {p.key: p.label for p in points}),
        error_text=None if rejected is None else rejected.error_text,
        confirm=None if rejected is None else rejected.confirm,
        is_chosen=is_chosen,
    )


def _chosen(answers: Mapping[str, StoredAnswer], rejected: RejectedAnswer | None) -> str:
    """開いた時に選ぶ社。直す物がある社、次にまだの社、そろっていれば最後に貼った社。"""
    if rejected is not None:
        return rejected.service
    for service in AI_SERVICES:
        if service.key not in answers:
            return service.key
    return max(answers.values(), key=lambda answer: answer.pasted_at).ai_service


def _headline(answers: Mapping[str, StoredAnswer], points: Sequence[Point]) -> str:
    compared = compare_points(
        points, {key: readings_from_json(answer.points_json) for key, answer in answers.items()}
    )
    return headline(compared, [s.label for s in AI_SERVICES if s.key in answers])


def _basis_text(prompt: StoredPrompt, today: date) -> str:
    price = f"{fmt.day_label(prompt.basis_date, today=today)}の株価"
    end = prompt.basis_period_end
    if end is None:
        return price
    period = f"{end.month}月期" if end.year == today.year else fmt.fiscal_period(end)
    return f"{price}と、{period}の決算"


def _hero(
    *,
    head: str,
    kind: str,
    other: str | None,
    ticker: str,
    prompt: StoredPrompt | None,
    answers: Mapping[str, StoredAnswer],
    points: Sequence[Point],
    stops: tuple[PromptStop, ...],
    today: date,
) -> HeroView:
    names = tuple(service.label for service in AI_SERVICES)
    if prompt is None:
        word = "文を作れません"
        return HeroView(
            view="close",
            title=f"{head}　{word}",
            gauges=(count_gauge((Cell.OFF,) * len(names), names=names),),
            symbol="!",
            word=word,
            sentence=stops[0].text,
            is_part=True,
        )
    cells = tuple(_cell(answers.get(s.key), kind, points) for s in AI_SERVICES)
    count = len(answers)
    lines: tuple[HeroLine, ...] = ()
    word = f"答え {count}/{len(names)} 社"
    if count < len(names):
        sentence = f"あと {len(names) - count} 社に頼めます"
    elif kind == KIND_THESIS:
        sentence = f"下書きが {len(names)} 社そろいました"
    else:
        # 見比べの 1 行は長いので、かっこの中を下の行に分ける
        sentence, _, detail = _headline(answers, points).partition("（")
        if detail:
            lines = (HeroLine(detail.removesuffix("）")),)
    if kind == KIND_COMPARE and other is not None:
        lines = (*lines, HeroLine(f"A＝{ticker}・B＝{other}"))
    return HeroView(
        view="close",
        title=f"{head}　{word}",
        gauges=(count_gauge(cells, names=names),),
        symbol="",
        word=word,
        sentence=sentence,
        lines=lines,
        date_text=_basis_text(prompt, today),
        is_part=True,
    )


def build_prompt_page(
    *,
    ticker: str,
    links: Sequence[ServiceLink],
    prompt: StoredPrompt | None,
    kind: str,
    other: str | None = None,
    answers: Sequence[StoredAnswer] = (),
    rejected: RejectedAnswer | None = None,
    stops: tuple[PromptStop, ...] = (),
    registered: bool = False,
    today: date | None = None,
) -> PromptPageView:
    """`prompt` が None なら本文を作れなかった画面（`stops` が空なら、長すぎたとき）。

    `other` は比べる相手の銘柄（`kind` が `compare` のときだけ）。
    """
    day = today or today_jst()
    thesis = kind == KIND_THESIS
    points = () if prompt is None else points_from_json(prompt.points_json)
    by_service = {answer.ai_service: answer for answer in answers}
    forms: tuple[AnswerFormView, ...] = ()
    if prompt is not None:
        chosen = _chosen(by_service, rejected)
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
                is_chosen=service.key == chosen,
                today=day,
            )
            for service in AI_SERVICES
        )
    title = THESIS_TITLE if thesis else READING_TITLE
    shown = ticker if other is None else compare_title(ticker, other)
    back_href = {KIND_THESIS: f"/holdings/{ticker}/thesis"}.get(kind, f"/holdings/{ticker}")
    if kind == KIND_COMPARE and other is not None:
        back_href = compare_path(ticker, other)
    stops = (stops or (PromptStop(TOO_LONG_TEXT),)) if prompt is None else ()
    saved = "・".join(s.label for s in AI_SERVICES if s.key in by_service)
    return PromptPageView(
        ticker=shown,
        # 比べは記号が 2 つで長いので、見出しの行には付けない（主役の「A＝…・B＝…」に出る）
        frame=FrameView(
            Tab.ASK,
            title,
            back_href=back_href,
            ticker=ticker if other is None else None,
            has_hero=True,
        ),
        title=title,
        hero=_hero(
            head=f"{shown} {title}",
            kind=kind,
            other=other,
            ticker=ticker,
            prompt=prompt,
            answers=by_service,
            points=points,
            stops=stops,
            today=day,
        ),
        step=3 if by_service or rejected is not None else 1,
        char_text=""
        if prompt is None
        else f"AI に渡す文。約 {max(100, round(len(prompt.prompt_text), -2)):,} 字",
        prompt_text=None if prompt is None else prompt.prompt_text,
        stops=stops,
        services=tuple(_service_link_view(link, link.key in by_service) for link in links),
        feedback_notes=(
            *((_TEMPORARY_NOTE,) if any(_is_temporary(link) for link in links) else ()),
            *_FEEDBACK_NOTES,
        ),
        saved_names=saved or None,
        drafts_href=f"{back_href}#drafts" if thesis else None,
        answers=forms,
        registered_text=REGISTERED_TEXT if registered else None,
    )
