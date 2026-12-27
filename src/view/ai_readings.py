"""「AI 解説」の節（銘柄の詳細・候補の画面・比べの画面。作り直し③ 設計 8-2・8-3・12 章）。
DB もテンプレートも触らない純粋関数。

Python が決めた事実の節には混ぜず、独立した 1 節にする。3 社の読みは 1 つにまとめず、論点ごとに並べる。
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date

from src.ai.answer_check import advice_notice, check_from_json, notices
from src.ai.points import points_from_json
from src.ai.prompt import NumberedFact, facts_from_json
from src.ai.readings import (
    DIRECTION_LABEL,
    POINT_STATE_TEXT,
    ComparedPoint,
    Direction,
    PointReading,
    PointState,
    Readings,
    compare_points,
    headline,
    reading_changes,
    readings_from_json,
)
from src.ai.services import AI_SERVICES
from src.storage.analysis_repo import KIND_COMPARE, StoredAnswer, StoredPrompt
from src.view import format as fmt
from src.view.prompt_page import today_jst, when_text

EMPTY_TEXT = "まだ解説はありません"
OLD_ONLY_TEXT = "前の形の答えは、記録で読めます"
ETF_TEXT = "ETF には、会社の資料を読む論点がありません"
NOT_PASTED_TEXT = "まだ保存していません"
UNREADABLE_TEXT = "? 読み取れませんでした（原文を見てください）"
_UNREAD_DIRECTION = "読み取れなかった"
_HIDDEN_REASON = "行動の勧めらしい語があるので、理由は原文で確かめてください"
# 見方の記号。色に頼らず、縦に並べて違いが分かる
_DIRECTION_SYMBOL = {
    Direction.GOOD: "▲",
    Direction.BAD: "▼",
    Direction.NEITHER: "－",
    Direction.UNKNOWN: "?",
    Direction.A_STRONGER: "◀",
    Direction.B_STRONGER: "▶",
    Direction.CLOSE: "－",
}

# 初期表示に出す順（そろった論点は折りたたみの中）
_OPEN_STATES = (PointState.SPLIT, PointState.DIFFERENT, PointState.SINGLE, PointState.UNREADABLE)


@dataclass(frozen=True)
class ServiceReadingView:
    """1 つの論点についての 1 社の読み。`refs_text` は根拠の番号。"""

    label: str
    direction_text: str
    refs_text: str
    reason: str
    symbol: str = "?"


@dataclass(frozen=True)
class PointCardView:
    """論点 1 つ。`facts` は、どれかの社が根拠に挙げた事実の番号・名前・その時の値。"""

    label: str
    state_text: str
    question: str
    readings: tuple[ServiceReadingView, ...]
    facts: tuple[str, ...]


@dataclass(frozen=True)
class ServiceTextView:
    label: str
    text: str


@dataclass(frozen=True)
class ServiceNotesView:
    """1 社の、逆の見方・資料から言えないこと・次に確かめる事実。"""

    label: str
    counter_view: str
    unknowns: str
    next_facts: str


@dataclass(frozen=True)
class AiReadingsView:
    """`message` があるとき（ETF・回答が無い）は、ほかの欄は空。`prompt_href` が None なら聞けない銘柄。"""

    prompt_href: str | None
    message: str | None = None
    old_note: str | None = None
    headline: str | None = None
    date_text: str | None = None  # 題の右端の日付（本文の元にした日）
    meta_text: str | None = None
    open_points: tuple[PointCardView, ...] = ()
    findings: tuple[ServiceTextView, ...] = ()
    gists: tuple[ServiceTextView, ...] = ()
    changes: tuple[str, ...] = ()
    same_points: tuple[PointCardView, ...] = ()
    notes: tuple[ServiceNotesView, ...] = ()
    raws: tuple[ServiceTextView, ...] = ()


def _short_name(fact: NumberedFact) -> str:
    """式や説明のかっこを外した名前。式は本文で読める。"""
    return fact.name.split("（", 1)[0]


def _fact_text(no: str, facts: Mapping[str, NumberedFact]) -> str:
    fact = facts.get(no)
    if fact is None:
        return f"{no} 本文に無い番号"
    tail = "" if fact.as_of is None else f"（{fact.as_of}）"
    return f"{no} {_short_name(fact)}: {fact.value}{tail}"


def _service_reading(label: str, reading: PointReading, *, hidden: bool) -> ServiceReadingView:
    if reading.direction is None:
        return ServiceReadingView(label, _UNREAD_DIRECTION, "", "")
    # 「どちらとも言えない」は、横の 2 語と長さをそろえて「中立」と書く
    text = "中立" if reading.direction is Direction.NEITHER else DIRECTION_LABEL[reading.direction]
    return ServiceReadingView(
        label=label,
        direction_text=text,
        refs_text="・".join(reading.refs),
        reason=_HIDDEN_REASON if hidden else reading.reason,
        symbol=_DIRECTION_SYMBOL[reading.direction],
    )


def _point_card(
    compared: ComparedPoint,
    facts: Mapping[str, NumberedFact],
    hidden: frozenset[str],
    good_word: str,
) -> PointCardView:
    labels = {service.key: service.label for service in AI_SERVICES}
    cited = sorted({ref for _, reading in compared.readings for ref in reading.refs})
    return PointCardView(
        label=compared.point.label,
        state_text=POINT_STATE_TEXT[compared.state],
        question=f"{compared.point.question}（{good_word}＝{compared.point.good}）",
        readings=tuple(
            _service_reading(labels[key], reading, hidden=key in hidden)
            for key, reading in compared.readings
        ),
        facts=tuple(_fact_text(ref, facts) for ref in cited),
    )


def _message(*, is_etf: bool, has_old: bool, prompt_href: str | None) -> AiReadingsView:
    if is_etf:
        return AiReadingsView(prompt_href=None, message=ETF_TEXT)
    return AiReadingsView(
        prompt_href=prompt_href, message=EMPTY_TEXT, old_note=OLD_ONLY_TEXT if has_old else None
    )


def build_ai_readings(
    prompt: StoredPrompt | None,
    answers: Sequence[StoredAnswer],
    *,
    previous: Mapping[str, Readings] | None,
    prompt_href: str | None,
    is_etf: bool = False,
    has_old: bool = False,
    today: date | None = None,
) -> AiReadingsView:
    """`previous` は、比べてよい前回の本文の、社ごとの読み（無ければ None＝初回）。

    `prompt_href` は、この読みを聞く画面（候補の画面のように、入口を別に出すときは None）。
    """
    if is_etf or prompt is None or not answers:
        return _message(is_etf=is_etf, has_old=has_old, prompt_href=prompt_href)

    points = points_from_json(prompt.points_json)
    facts = {fact.no: fact for fact in facts_from_json(prompt.facts_json)}
    by_service = {answer.ai_service: answer for answer in answers}
    readings = {key: readings_from_json(answer.points_json) for key, answer in by_service.items()}
    checks = {key: check_from_json(answer.check_json) for key, answer in by_service.items()}
    advice = {key: advice_notice(check) for key, check in checks.items() if check is not None}
    hidden = frozenset(key for key, text in advice.items() if text is not None)
    compared = compare_points(points, readings)
    pasted = [service for service in AI_SERVICES if service.key in by_service]
    labels = {point.key: point.label for point in points}
    good_word = "強い" if prompt.kind == KIND_COMPARE else "良い"

    findings = []
    for service in pasted:
        check = checks[service.key]
        for text in () if check is None else notices(check, labels):
            findings.append(ServiceTextView(service.label, text))
    gists = [
        ServiceTextView(
            service.label,
            NOT_PASTED_TEXT
            if service.key not in by_service
            else advice.get(service.key) or by_service[service.key].gist or UNREADABLE_TEXT,
        )
        for service in AI_SERVICES
    ]
    latest = max(answer.pasted_at for answer in answers)
    day = today or today_jst()
    return AiReadingsView(
        prompt_href=prompt_href,
        headline=headline(compared, [service.label for service in pasted]),
        date_text=fmt.day_label(prompt.basis_date, today=day),
        meta_text=f"最後に保存 {when_text(latest, today=day)}",
        open_points=tuple(
            _point_card(c, facts, hidden, good_word)
            for state in _OPEN_STATES
            for c in compared
            if c.state is state
        ),
        findings=tuple(findings),
        gists=tuple(gists),
        changes=reading_changes(previous, readings, points)[1],
        same_points=tuple(
            _point_card(c, facts, hidden, good_word) for c in compared if c.state is PointState.SAME
        ),
        notes=tuple(
            ServiceNotesView(
                service.label,
                by_service[service.key].counter_view or UNREADABLE_TEXT,
                by_service[service.key].unknowns or UNREADABLE_TEXT,
                by_service[service.key].next_facts or UNREADABLE_TEXT,
            )
            for service in pasted
        ),
        raws=tuple(ServiceTextView(s.label, by_service[s.key].raw_text) for s in pasted),
    )
