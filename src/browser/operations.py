"""ブラウザの書き込みの分類と、ぶつかったときの当て直しの判定（P2 Task 3。計画 0 節の判断 7〜10）。

ブラウザでは、書き込み（POST）を置き場②へ送る前に、その操作が何を変えるのかを `describe` で控える。
別の端末が先に書いていて送れなかったとき、最新を読み直した DB に対して `decide` で
「当て直す／もう入っている／当てない」を決める。判定はその書き込みの中の 1 回だけで、後でやり直さない。

- 追記だけの書き込み（`append`。決算日の手入力）は判定せずに当て直す。
  二重は操作の番号（`applied_operations`）で防ぐ。
- 編集・削除は、最新の対象が反映の前（`base_hash`）と同じときだけ当て直す。
- 新しく足す操作は、最新に対象が無ければ当て直し、同じ中身が既にあれば保存済みとする。
- 宛先に id を含む書き込みは、id ではなく自然な鍵（ticker・プロンプトのハッシュ・資料メモの保存の日時と
  質問の鍵）で対象を決め、当て直すときに `rebind` で最新の id に書き換える。仮説の採用は、対象を
  その銘柄の今の仮説（ticker）で決め、採る下書きは本文のハッシュと社で引き直す。

⚠ alembic を読まない（ブラウザの中の Pyodide でも読み込める）。PC のサーバーはこのファイルを使わない。
"""

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from typing import Any, Literal
from urllib.parse import parse_qs

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.ai.services import AI_SERVICES
from src.domain.types import InstrumentStatus
from src.storage.ai_links_repo import load_ai_links
from src.storage.analysis_repo import (
    KIND_THESIS,
    draft_from_values,
    draft_values,
    ensure_prompt,
    prompt_key,
)
from src.storage.models import (
    AnalysisAnswer,
    AnalysisPrompt,
    AppliedOperation,
    AppSettings,
    CandidatePass,
    FilingMemo,
    Instrument,
    SignalEvent,
    Thesis,
)
from src.view.instruments_form import parse_candidate_form, parse_holding_form

Policy = Literal["append", "guarded"]
# 削除は "edit" に含める（対象が反映の前と同じときだけ当てる）
Change = Literal["create", "edit"]
Decision = Literal["reapply", "saved", "conflict"]

ABSENT = "absent"

# プロンプトを開く GET は ensure_prompt で行を足すが、それだけでは送らない（判断 9）。
# 書き込みの判定（`isWriteRequest`）から外すルートとして、分類の側にも名前を持つ
PROMPT_GET_ROUTES = (
    "GET /holdings/{ticker}/prompt",
    "GET /holdings/{ticker}/thesis/prompt",
    "GET /holdings/{ticker}/compare/{other}/prompt",
)

# ブラウザでは扱わない書き込み（Worker が 405 の画面「この操作はブラウザでは使えません」を返す）
# （CSV の取り込みを外したので、今は空）
EXCLUDED_WRITES: frozenset[str] = frozenset()

_FORM_CONTENT_TYPE = "application/x-www-form-urlencoded"
_UNKNOWN_INSTRUMENT_KEY = ("instrument", "")


@dataclass(frozen=True)
class RouteSpec:
    """書き込みのルート 1 つの分類。`kind` は `describe`・`rebind` の分け方、`pattern` は実際のパスの照合。

    `judges` は、保存の後に株価の取得と合図の判定を起こすか（判定が変わりうる書き込みだけ）。
    """

    policy: Policy
    kind: str
    pattern: re.Pattern[str]
    judges: bool


def _spec(template: str, policy: Policy, kind: str, *, judges: bool = False) -> tuple[str, RouteSpec]:
    """`POST /holdings/{ticker}/earnings` の形の鍵から、パスを照合する正規表現を作る。"""
    path = template.split(" ", 1)[1]
    regex = re.sub(r"\{(\w+)\}", r"(?P<\1>[^/]+)", re.escape(path).replace(r"\{", "{").replace(r"\}", "}"))
    return template, RouteSpec(policy=policy, kind=kind, pattern=re.compile(f"^{regex}$"), judges=judges)


# 書き込みのルートの分類（計画 Task 3 の表。鍵は「メソッド パスの型」で FastAPI のルートと同じ書き方）
ROUTES: dict[str, RouteSpec] = dict(
    (
        _spec("POST /holdings/{ticker}/earnings", "append", "earnings"),
        _spec("POST /holdings/{ticker}/signals/{event_id}/decision", "guarded", "decision"),
        _spec("POST /holdings/{ticker}/sold", "guarded", "sold", judges=True),
        _spec("POST /holdings/{ticker}/segment", "guarded", "segment", judges=True),
        _spec("POST /holdings/{ticker}/segment/undo", "guarded", "segment_undo", judges=True),
        _spec("POST /settings/instruments/{instrument_id}/hold", "guarded", "hold", judges=True),
        _spec("POST /settings/instruments/{instrument_id}/undo-sold", "guarded", "undo_sold", judges=True),
        _spec("POST /settings/instruments/new/holding", "guarded", "new_holding", judges=True),
        _spec("POST /settings/instruments/new/candidate", "guarded", "new_candidate", judges=True),
        _spec("POST /settings/instruments/{instrument_id}/edit", "guarded", "edit_instrument", judges=True),
        _spec("POST /settings/instruments/{instrument_id}/delete", "guarded", "delete_instrument", judges=True),
        _spec("POST /holdings/{ticker}/prompt/{prompt_id}/answers/{service}", "guarded", "answer"),
        _spec("POST /settings/rules/edit", "guarded", "rules", judges=True),
        _spec("POST /settings/rules/reset", "guarded", "rules_reset", judges=True),
        _spec("POST /system/ai-links", "guarded", "ai_links"),
        _spec("POST /candidates/{ticker}/register", "guarded", "register_candidate", judges=True),
        _spec("POST /candidates/{ticker}/pass", "append", "pass"),
        _spec("POST /candidates/{ticker}/pass/{pass_id}/undo", "guarded", "pass_undo"),
        # 資料メモは合図の判定に関係しない
        _spec("POST /holdings/{ticker}/filings/memos", "append", "memo"),
        _spec("POST /holdings/{ticker}/filings/memos/{memo_id}/use", "guarded", "memo_use"),
        _spec("POST /holdings/{ticker}/filings/memos/{memo_id}/delete", "guarded", "memo_delete"),
        _spec(
            "POST /holdings/{ticker}/thesis/adopt/{prompt_id}/{service}",
            "guarded",
            "thesis_adopt",
            judges=True,
        ),
    )
)


# アプリが自分で起こす書き込み（画面の要求ではないのでルートの表には入れない。P3 Task 9）。
# 乗換の判定のさかのぼりの保存は追記だけ（判定はやり直せばよい）、API キーの変更は反映の前のキーのハッシュが
# 最新と同じときだけ当て直す（`price_entry.price_key_hash`）
INTERNAL_WRITES: dict[str, Policy] = {"rotation-backfill": "append", "price-api-key": "guarded"}


@dataclass(frozen=True)
class Described:
    """書き込み 1 件の説明。送る前に控え、ぶつかったときの判定に使う。

    `label` は日本語の短い説明。`change` は書き込みの前の DB で決める（対象が無ければ "create"）。
    `rebind` は当て直すときに宛先を最新に引き直す材料（回答では本文の行の控え
    `analysis_repo.draft_values`。それ以外は空）。
    `judges` はルートの分類の値（Worker はこれを読んで、保存の後に判定を起こす）。
    """

    label: str
    policy: Policy
    change: Change
    target_key: str
    base_hash: str
    rebind: dict[str, Any]
    judges: bool = False


# ---- ハッシュ ----


def _json_default(value: object) -> str:
    if isinstance(value, datetime | date):
        return value.isoformat()
    raise TypeError(f"JSON にできない値: {type(value).__name__}")


def _canonical_hash(value: object) -> str:
    """正規の JSON（`ensure_ascii=False`・`sort_keys=True`・区切り `(",", ":")`）の sha256（16 進）。"""
    text = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=_json_default
    )
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _row_values(row: Any, exclude: frozenset[str] = frozenset()) -> dict[str, Any]:
    """ORM の行の列名→値。`exclude` の列は入れない。"""
    return {c.name: getattr(row, c.name) for c in row.__table__.columns if c.name not in exclude}


_INSTRUMENT_EXCLUDED = frozenset({"id", "created_at", "updated_at"})
# 運用ルールのハッシュに入れない列。API キーは別の仕組みで扱う（P3 判断 13）
_SETTINGS_EXCLUDED = frozenset({"twelve_data_api_key"})


def _key_text(*parts: str) -> str:
    return json.dumps(list(parts), ensure_ascii=False, separators=(",", ":"))


_ID_RE = re.compile(r"[0-9]{1,18}")


def _safe_id(text: str) -> int | None:
    """宛先の id の文字列を整数にする。半角数字 1〜18 桁のときだけ読み、それ以外は `None`（引けない扱い）。

    18 桁までなら SQLite の INTEGER（2^63-1）に収まる。数字でない・桁の多すぎる値は、
    ルートでは FastAPI の整数の変換が 422 にして反映されないので、ここで例外にせず引けない宛先にする。
    """
    return int(text) if _ID_RE.fullmatch(text) else None


def _instrument_by_ticker(session: Session, ticker: str) -> Instrument | None:
    if not ticker:
        return None
    return session.scalars(select(Instrument).where(Instrument.ticker == ticker)).first()


def _answer_row(
    session: Session, ticker: str, kind: str, prompt_sha256: str, service: str
) -> AnalysisAnswer | None:
    instrument = _instrument_by_ticker(session, ticker)
    if instrument is None:
        return None
    prompt = _prompt_by_natural_key(session, instrument.id, kind, prompt_sha256)
    if prompt is None:
        return None
    return session.scalars(
        select(AnalysisAnswer).where(
            AnalysisAnswer.prompt_id == prompt.id, AnalysisAnswer.ai_service == service
        )
    ).first()


def _prompt_by_natural_key(
    session: Session, instrument_id: int, kind: str, prompt_sha256: str
) -> AnalysisPrompt | None:
    """プロンプトの自然な鍵 `(銘柄, kind, prompt_sha256)`（表の一意制約と同じ）で引く。"""
    return session.scalars(
        select(AnalysisPrompt).where(
            AnalysisPrompt.instrument_id == instrument_id,
            AnalysisPrompt.kind == kind,
            AnalysisPrompt.prompt_sha256 == prompt_sha256,
        )
    ).first()


def _signal_row(
    session: Session, ticker: str, run_no: str, kind: str, occurred_on: str, stage: str
) -> SignalEvent | None:
    """合図の自然な鍵（銘柄・回・種別・発生日・段）で引く。読めない値は引けない扱い。"""
    instrument = _instrument_by_ticker(session, ticker)
    run, step = _safe_id(run_no), _safe_id(stage)
    try:
        day = date.fromisoformat(occurred_on)
    except ValueError:
        return None
    if instrument is None or run is None or step is None:
        return None
    return session.scalars(
        select(SignalEvent).where(
            SignalEvent.instrument_id == instrument.id,
            SignalEvent.run_no == run,
            SignalEvent.kind == kind,
            SignalEvent.occurred_on == day,
            SignalEvent.stage == step,
        )
    ).first()


def _pass_row(session: Session, ticker: str, segment: str, passed_on: str) -> CandidatePass | None:
    """見送りの自然な鍵（銘柄・枠・日。表の一意制約と同じ）で引く。読めない値は引けない扱い。"""
    try:
        day = date.fromisoformat(passed_on)
    except ValueError:
        return None
    return session.scalars(
        select(CandidatePass).where(
            CandidatePass.ticker == ticker,
            CandidatePass.segment == segment,
            CandidatePass.passed_on == day,
        )
    ).first()


def _memo_row(session: Session, ticker: str, created_at: str, question_key: str) -> FilingMemo | None:
    """資料メモの自然な鍵（銘柄・保存した日時・質問の鍵）で引く。読めない値は引けない扱い。"""
    instrument = _instrument_by_ticker(session, ticker)
    try:
        stamp = datetime.fromisoformat(created_at)
    except ValueError:
        return None
    if instrument is None:
        return None
    return session.scalars(
        select(FilingMemo).where(
            FilingMemo.instrument_id == instrument.id,
            FilingMemo.created_at == stamp,
            FilingMemo.question_key == question_key,
        )
    ).first()


def _thesis_state(session: Session, instrument: Instrument) -> dict[str, Any]:
    """仮説の採用が前提にするもの: 銘柄の状態・番号・枠と、今の仮説（持っていなければ 0 番）。"""
    holding = instrument.status == InstrumentStatus.HOLDING
    current = session.scalars(
        select(Thesis).where(
            Thesis.instrument_id == instrument.id,
            Thesis.position_no == (instrument.position_no if holding else 0),
            Thesis.closed_at.is_(None),
        )
    ).first()
    return {
        "status": instrument.status,
        "position_no": instrument.position_no,
        "segment": instrument.segment,
        "current": None
        if current is None
        else {"adopted_at": current.adopted_at, "what_grows": current.what_grows},
    }


def target_hash(session: Session, target_key: str) -> str:
    """対象の中身のハッシュ。無い対象は `"absent"`。

    ハッシュに入れるもの: 銘柄は `id`・`created_at`・`updated_at` を除く列／回答は `raw_text` だけ／
    合図は `decision` だけ（ほかの端末の判定で `resolved_on` などが変わっても、ぶつかったことにしない）／
    運用ルールは `app_settings` の全行（主キーの順。API キーの列は除く）。
    AI の開き先は `ai_service_links` の社と URL（社の順）。
    仮説の採用は銘柄の `status`・`position_no`・`segment` と、今の仮説の `adopted_at`・`what_grows`。
    見送りは `id`・`created_at` を除く列。資料メモは `id`・`instrument_id` を除く列。
    追記だけの対象（決算日・見送り・資料メモの保存）は判定に使わないので、ハッシュを持たず `"absent"` を返す。
    """
    parts = json.loads(target_key)
    match parts:
        case ["instrument", str(ticker)]:
            row = _instrument_by_ticker(session, ticker)
            return ABSENT if row is None else _canonical_hash(_row_values(row, _INSTRUMENT_EXCLUDED))
        case ["answer", str(ticker), str(kind), str(prompt_sha256), str(service)]:
            answer = _answer_row(session, ticker, kind, prompt_sha256, service)
            return ABSENT if answer is None else _canonical_hash({"raw_text": answer.raw_text})
        case ["settings", "rules"]:
            rules = session.scalars(select(AppSettings).order_by(AppSettings.id)).all()
            return _canonical_hash([_row_values(r, _SETTINGS_EXCLUDED) for r in rules]) if rules else ABSENT
        case ["settings", "ai-links"]:
            links = load_ai_links(session)
            return _canonical_hash(links) if links else ABSENT
        case ["signal", str(ticker), str(run_no), str(kind), str(occurred_on), str(stage)]:
            event = _signal_row(session, ticker, run_no, kind, occurred_on, stage)
            return ABSENT if event is None else _canonical_hash({"decision": event.decision})
        case ["thesis", str(ticker)]:
            row = _instrument_by_ticker(session, ticker)
            return ABSENT if row is None else _canonical_hash(_thesis_state(session, row))
        case ["earnings", _] | ["pass", _] | ["memo", _]:
            return ABSENT
        case ["memo", str(ticker), str(created_at), str(question_key)]:
            memo = _memo_row(session, ticker, created_at, question_key)
            if memo is None:
                return ABSENT
            return _canonical_hash(_row_values(memo, frozenset({"id", "instrument_id"})))
        case ["pass", str(ticker), str(segment), str(passed_on)]:
            passed = _pass_row(session, ticker, segment, passed_on)
            if passed is None:
                return ABSENT
            return _canonical_hash(_row_values(passed, frozenset({"id", "created_at"})))
    raise ValueError(f"知らない対象: {target_key}")


# ---- describe ----


def _match(method: str, path: str) -> tuple[RouteSpec, dict[str, str]] | None:
    if method.upper() != "POST":
        return None
    for template, spec in ROUTES.items():
        matched = spec.pattern.match(path)
        if matched is not None:
            return spec, matched.groupdict()
    return None


def _form_values(content_type: str, body: bytes) -> dict[str, str]:
    """urlencoded の本文を、ルートの `request.form().items()` と同じく最後の値の辞書にする。"""
    if content_type.split(";", 1)[0].strip().lower() != _FORM_CONTENT_TYPE:
        return {}
    parsed = parse_qs(body.decode("latin-1"), keep_blank_values=True)
    return {key: values[-1] for key, values in parsed.items()}


def _ticker_from_new_form(kind: str, content_type: str, body: bytes) -> str:
    """新しい銘柄の本文から、ルートと同じ正規化で ticker を決める。検査に落ちたら空。"""
    parse = parse_holding_form if kind == "new_holding" else parse_candidate_form
    parsed, _errors = parse(_form_values(content_type, body))
    return parsed.ticker if parsed is not None else ""


def _service_label(service: str) -> str:
    return next((s.label for s in AI_SERVICES if s.key == service), service)


def _describe_instrument(
    session: Session, spec: RouteSpec, ticker: str, label_head: str, change: Change
) -> Described:
    key = _key_text("instrument", ticker)
    label = f"{label_head} {ticker}" if ticker else label_head
    return Described(label, spec.policy, change, key, target_hash(session, key), {})


def _describe_answer(
    session: Session, spec: RouteSpec, params: Mapping[str, str]
) -> Described:
    ticker = params["ticker"]
    service = params["service"]
    label = f"回答の貼り戻し {ticker}（{_service_label(service)}）"
    instrument = _instrument_by_ticker(session, ticker)
    prompt_id = _safe_id(params["prompt_id"])
    prompt = (
        session.get(AnalysisPrompt, prompt_id)
        if instrument is not None and prompt_id is not None
        else None
    )
    if (
        instrument is None
        or prompt is None
        or prompt.instrument_id != instrument.id
        or prompt.policy_version is None  # 前の形の本文には貼れない
    ):
        # 宛先が引けない（ルートは 404 になり反映されない）。空の鍵にして、当て直しの対象にならない形にする
        return Described(label, spec.policy, "create", _key_text("answer", ticker, "", "", service), ABSENT, {})
    key = _key_text("answer", ticker, prompt.kind, prompt.prompt_sha256, service)
    base = target_hash(session, key)
    return Described(
        label,
        spec.policy,
        "create" if base == ABSENT else "edit",
        key,
        base,
        draft_values(prompt),
    )


def _describe_decision(
    session: Session, spec: RouteSpec, params: Mapping[str, str]
) -> Described:
    ticker = params["ticker"]
    label = f"合図への判断 {ticker}"
    instrument = _instrument_by_ticker(session, ticker)
    event_id = _safe_id(params["event_id"])
    event = session.get(SignalEvent, event_id) if event_id is not None else None
    if instrument is None or event is None or event.instrument_id != instrument.id:
        # 宛先が引けない（ルートは 404 になり反映されない）
        key = _key_text("signal", ticker, "", "", "", "")
        return Described(label, spec.policy, "edit", key, ABSENT, {})
    key = _key_text(
        "signal",
        ticker,
        str(event.run_no),
        event.kind,
        event.occurred_on.isoformat(),
        str(event.stage),
    )
    return Described(label, spec.policy, "edit", key, target_hash(session, key), {})


def _describe_pass_undo(
    session: Session, spec: RouteSpec, params: Mapping[str, str]
) -> Described:
    ticker = params["ticker"].upper()
    label = f"見送りの取り消し {ticker}"
    pass_id = _safe_id(params["pass_id"])
    row = session.get(CandidatePass, pass_id) if pass_id is not None else None
    if row is None or row.ticker != ticker:
        # 宛先が引けない（ルートは 404 になり反映されない）
        return Described(label, spec.policy, "edit", _key_text("pass", ticker, "", ""), ABSENT, {})
    key = _key_text("pass", ticker, row.segment, row.passed_on.isoformat())
    return Described(label, spec.policy, "edit", key, target_hash(session, key), {})


_MEMO_OPERATIONS = {"memo_use": "資料メモの切り替え", "memo_delete": "資料メモの削除"}


def _describe_memo_change(
    session: Session, spec: RouteSpec, params: Mapping[str, str]
) -> Described:
    ticker = params["ticker"]
    label = f"{_MEMO_OPERATIONS[spec.kind]} {ticker}"
    instrument = _instrument_by_ticker(session, ticker)
    memo_id = _safe_id(params["memo_id"])
    row = session.get(FilingMemo, memo_id) if memo_id is not None else None
    if instrument is None or row is None or row.instrument_id != instrument.id:
        # 宛先が引けない（ルートは 404 になり反映されない）
        return Described(label, spec.policy, "edit", _key_text("memo", ticker, "", ""), ABSENT, {})
    key = _key_text("memo", ticker, row.created_at.isoformat(), row.question_key)
    return Described(label, spec.policy, "edit", key, target_hash(session, key), {})


def _describe_thesis_adopt(
    session: Session, spec: RouteSpec, params: Mapping[str, str]
) -> Described:
    ticker = params["ticker"]
    service = params["service"]
    label = f"仮説の採用 {ticker}（{_service_label(service)}）"
    instrument = _instrument_by_ticker(session, ticker)
    prompt_id = _safe_id(params["prompt_id"])
    prompt = session.get(AnalysisPrompt, prompt_id) if prompt_id is not None else None
    # 採る下書きが引けない（ルートは 404 になり反映されない）ときは、当て直しの材料を持たない
    draft: dict[str, Any] = {}
    if (
        instrument is not None
        and prompt is not None
        and prompt.instrument_id == instrument.id
        and prompt.kind == KIND_THESIS
    ):
        answer_key = _key_text("answer", ticker, prompt.kind, prompt.prompt_sha256, service)
        draft = {
            "kind": prompt.kind,
            "prompt_sha256": prompt.prompt_sha256,
            "service": service,
            "answer_hash": target_hash(session, answer_key),
        }
    key = _key_text("thesis", ticker)
    return Described(label, spec.policy, "edit", key, target_hash(session, key), draft)


# 銘柄を対象にする操作の表示名（宛先が ticker のものと id のもの）
_TICKER_OPERATIONS = {"sold": "売却の記録", "segment": "枠の変更", "segment_undo": "枠の変更の取り消し"}
_ID_OPERATIONS = {"hold": "購入の記録", "undo_sold": "売却の取り消し"}


def describe(
    session: Session, method: str, path: str, content_type: str, body: bytes
) -> Described | None:
    """書き込みの要求を説明する。分類に無ければ `None`。

    本文を読むのは新しい銘柄の 2 つ（保有・候補の登録）だけ。反映の前の DB（`session`）で `base_hash` を決める。
    """
    matched = _match(method, path)
    if matched is None:
        return None
    spec, params = matched
    return replace(_describe_route(session, spec, params, content_type, body), judges=spec.judges)


def _describe_route(
    session: Session, spec: RouteSpec, params: Mapping[str, str], content_type: str, body: bytes
) -> Described:
    match spec.kind:
        case "earnings":
            ticker = params["ticker"]
            return Described(
                f"決算日の入力 {ticker}", spec.policy, "create", _key_text("earnings", ticker), ABSENT, {}
            )
        case "pass":
            ticker = params["ticker"].upper()
            return Described(
                f"候補の見送り {ticker}", spec.policy, "create", _key_text("pass", ticker), ABSENT, {}
            )
        case "pass_undo":
            return _describe_pass_undo(session, spec, params)
        case "memo":
            ticker = params["ticker"]
            return Described(
                f"資料メモの保存 {ticker}", spec.policy, "create", _key_text("memo", ticker), ABSENT, {}
            )
        case "memo_use" | "memo_delete":
            return _describe_memo_change(session, spec, params)
        case "new_holding" | "new_candidate":
            ticker = _ticker_from_new_form(spec.kind, content_type, body)
            head = "保有の登録" if spec.kind == "new_holding" else "候補の登録"
            return _describe_instrument(session, spec, ticker, head, "create")
        case "register_candidate":
            # 新しい候補の登録と同じ扱い。本文には移る先しか無いので、ticker はパスから取る
            return _describe_instrument(session, spec, params["ticker"].upper(), "候補の登録", "create")
        case "edit_instrument" | "delete_instrument":
            instrument_id = _safe_id(params["instrument_id"])
            row = session.get(Instrument, instrument_id) if instrument_id is not None else None
            head = "銘柄の編集" if spec.kind == "edit_instrument" else "銘柄の削除"
            return _describe_instrument(session, spec, row.ticker if row is not None else "", head, "edit")
        case "answer":
            return _describe_answer(session, spec, params)
        case "decision":
            return _describe_decision(session, spec, params)
        case "thesis_adopt":
            return _describe_thesis_adopt(session, spec, params)
        case "sold" | "segment" | "segment_undo":
            return _describe_instrument(
                session, spec, params["ticker"], _TICKER_OPERATIONS[spec.kind], "edit"
            )
        case "hold" | "undo_sold":
            instrument_id = _safe_id(params["instrument_id"])
            row = session.get(Instrument, instrument_id) if instrument_id is not None else None
            return _describe_instrument(
                session,
                spec,
                row.ticker if row is not None else "",
                _ID_OPERATIONS[spec.kind],
                "edit",
            )
        case "rules" | "rules_reset":
            key = _key_text("settings", "rules")
            label = "線の値の変更" if spec.kind == "rules" else "線の値を既定に戻す"
            return Described(label, spec.policy, "edit", key, target_hash(session, key), {})
        case "ai_links":
            key = _key_text("settings", "ai-links")
            return Described("AI の開き先の変更", spec.policy, "edit", key, target_hash(session, key), {})
    raise AssertionError(f"分類の kind が未対応: {spec.kind}")


def describe_internal(kind: str, *, key_hash: str = "") -> Described:
    """アプリが起こす書き込み（`INTERNAL_WRITES`）の説明。

    `price-api-key` の `base_hash` は、反映の前のキーのハッシュ（`price_entry.price_key_hash`。空は渡せない）。
    分類に無い `kind` は `ValueError`。
    """
    policy = INTERNAL_WRITES.get(kind)
    if policy is None:
        raise ValueError(f"知らない内部の書き込み: {kind}")
    if kind == "rotation-backfill":
        return Described("合図の判定", policy, "create", _key_text(kind), ABSENT, {})
    if not key_hash:
        raise ValueError("反映の前のキーのハッシュが要ります")
    return Described("株価の API キー", policy, "edit", _key_text("settings", kind), key_hash, {})


# ---- 当て直し ----


def rebind(
    session: Session, path: str, target_key: str, rebind: Mapping[str, Any]
) -> str | None:
    """宛先を最新の id に書き換えたパスを返す。対象の銘柄が無いなど引けなければ `None`。

    id を含まないパスはそのまま返す。回答は自然な鍵 `(銘柄, kind, prompt_sha256)` で最新のプロンプトを引き、
    無ければ `ensure_prompt` で足してその id にする（判断 9・10）。
    合図への判断は、自然な鍵で最新の合図の id に引き直す。
    仮説の採用は、本文の自然な鍵で最新の本文を引く。本文か、その社の回答が無いか、回答が選んだ時と違えば
    `None`（下書きの本文と回答は、採用より先に別の書き込みで送ってあるので、ここでは足さない）。
    """
    matched = _match("POST", path)
    if matched is None:
        return None
    spec, params = matched
    parts = json.loads(target_key)
    if not isinstance(parts, list):  # 鍵は文字列の配列。数値・null・オブジェクトは壊れた記録
        return None
    match spec.kind:
        case "edit_instrument" | "delete_instrument":
            if len(parts) != 2:
                return None
            row = _instrument_by_ticker(session, str(parts[1]))
            if row is None:
                return None
            action = "edit" if spec.kind == "edit_instrument" else "delete"
            return f"/settings/instruments/{row.id}/{action}"
        case "hold" | "undo_sold":
            if len(parts) != 2:
                return None
            row = _instrument_by_ticker(session, str(parts[1]))
            if row is None:
                return None
            action = "hold" if spec.kind == "hold" else "undo-sold"
            return f"/settings/instruments/{row.id}/{action}"
        case "decision":
            if len(parts) != 6:
                return None
            _, ticker, run_no, kind, occurred_on, stage = (str(p) for p in parts)
            event = _signal_row(session, ticker, run_no, kind, occurred_on, stage)
            return None if event is None else f"/holdings/{ticker}/signals/{event.id}/decision"
        case "pass_undo":
            if len(parts) != 4:
                return None
            _, ticker, segment, passed_on = (str(p) for p in parts)
            passed = _pass_row(session, ticker, segment, passed_on)
            return None if passed is None else f"/candidates/{ticker}/pass/{passed.id}/undo"
        case "memo_use" | "memo_delete":
            if len(parts) != 4:
                return None
            _, ticker, created_at, question_key = (str(p) for p in parts)
            memo = _memo_row(session, ticker, created_at, question_key)
            action = "use" if spec.kind == "memo_use" else "delete"
            return None if memo is None else f"/holdings/{ticker}/filings/memos/{memo.id}/{action}"
        case "answer":
            return _rebind_answer(session, params, parts, rebind)
        case "thesis_adopt":
            return _rebind_thesis_adopt(session, parts, rebind)
        case _:
            return path


def _rebind_answer(
    session: Session, params: Mapping[str, str], parts: list[Any], rebind: Mapping[str, Any]
) -> str | None:
    if len(parts) != 5 or not isinstance(rebind, Mapping):
        return None
    _, ticker, kind, prompt_sha256, service = (str(p) for p in parts)
    instrument = _instrument_by_ticker(session, ticker)
    if instrument is None:
        return None
    prompt = _prompt_by_natural_key(session, instrument.id, kind, prompt_sha256)
    if prompt is None:
        try:
            draft = draft_from_values(instrument.id, rebind)
            created_at = datetime.fromisoformat(str(rebind.get("created_at")))
        except ValueError:
            return None
        if (draft.kind, prompt_key(draft.prompt_text, draft.position_no, draft.thesis_id)) != (
            kind,
            prompt_sha256,
        ):
            return None  # 記録が壊れている。鍵と違うプロンプトを足さない
        prompt_id = ensure_prompt(session, draft, now=created_at).id
    else:
        prompt_id = prompt.id
    return f"/holdings/{ticker}/prompt/{prompt_id}/answers/{service}"


def _rebind_thesis_adopt(
    session: Session, parts: list[Any], rebind: Mapping[str, Any]
) -> str | None:
    if len(parts) != 2 or not isinstance(rebind, Mapping):
        return None
    ticker = str(parts[1])
    kind, prompt_sha256, service = (rebind.get(name) for name in ("kind", "prompt_sha256", "service"))
    if kind != KIND_THESIS or not isinstance(prompt_sha256, str) or not isinstance(service, str):
        return None
    answer = _answer_row(session, ticker, kind, prompt_sha256, service)
    answer_key = _key_text("answer", ticker, kind, prompt_sha256, service)
    if answer is None or target_hash(session, answer_key) != rebind.get("answer_hash"):
        return None
    return f"/holdings/{ticker}/thesis/adopt/{answer.prompt_id}/{service}"


def decide(
    policy: Policy,
    change: Change,
    *,
    latest_hash: str,
    base_hash: str,
    result_hash: str,
) -> Decision:
    """最新を読み直した後の当て直しの判定（判断 7・8）。操作の番号での判定は、この前に済ませる。

    - `append`: 常に `"reapply"`。
    - `"edit"`: 最新が反映の前と同じなら `"reapply"`、違えば `"conflict"`（別の端末が同じ結果にしていても）。
    - `"create"`: 最新に対象が無ければ `"reapply"`、反映の後と同じなら `"saved"`、それ以外は `"conflict"`。
    """
    if policy == "append":
        return "reapply"
    if change == "edit":
        return "reapply" if latest_hash == base_hash else "conflict"
    if latest_hash == ABSENT:
        return "reapply"
    if latest_hash == result_hash:
        return "saved"
    return "conflict"


# ---- 操作の番号（applied_operations） ----


def is_applied(session: Session, op_id: str) -> bool:
    return session.get(AppliedOperation, op_id) is not None


def record_applied(session: Session, op_id: str) -> None:
    """操作の番号を記録して commit する。同じ番号が既にあれば何もしない。"""
    if session.get(AppliedOperation, op_id) is None:
        session.add(AppliedOperation(op_id=op_id, applied_at=datetime.now(UTC).replace(tzinfo=None)))
    session.commit()


def applied_ids(session: Session) -> list[str]:
    """記録した操作の番号（記録の古い順）。"""
    rows = session.scalars(
        select(AppliedOperation).order_by(AppliedOperation.applied_at, AppliedOperation.op_id)
    ).all()
    return [row.op_id for row in rows]
