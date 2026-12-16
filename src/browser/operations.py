"""ブラウザの書き込みの分類と、ぶつかったときの当て直しの判定（P2 Task 3。計画 0 節の判断 7〜10）。

ブラウザでは、書き込み（POST）を置き場②へ送る前に、その操作が何を変えるのかを `describe` で控える。
別の端末が先に書いていて送れなかったとき、最新を読み直した DB に対して `decide` で
「当て直す／もう入っている／当てない」を決める。判定はその書き込みの中の 1 回だけで、後でやり直さない。

- 追記だけの書き込み（`append`。決算日の手入力・配当 CSV の取り込み）は判定せずに当て直す。
  二重は操作の番号（`applied_operations`）で防ぐ。
- 編集・削除は、最新の対象が反映の前（`base_hash`）と同じときだけ当て直す。
- 新しく足す操作は、最新に対象が無ければ当て直し、同じ中身が既にあれば保存済みとする。
- 宛先に id を含む書き込みは、id ではなく自然な鍵（ticker・プロンプトのハッシュ）で対象を決め、
  当て直すときに `rebind` で最新の id に書き換える。

⚠ alembic を読まない（ブラウザの中の Pyodide でも読み込める）。PC のサーバーはこのファイルを使わない。
"""

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, Literal
from urllib.parse import parse_qs

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.ai.services import AI_SERVICES
from src.storage.analysis_repo import ensure_prompt
from src.storage.models import (
    AiServiceLink,
    AnalysisAnswer,
    AnalysisPrompt,
    AppliedOperation,
    AppSettings,
    Instrument,
)
from src.view.instruments_form import parse_candidate_form, parse_holding_form

Policy = Literal["append", "guarded"]
# 削除は "edit" に含める（対象が反映の前と同じときだけ当てる）
Change = Literal["create", "edit"]
Decision = Literal["reapply", "saved", "conflict"]

ABSENT = "absent"

# プロンプトを開く GET は ensure_prompt で行を足すが、それだけでは送らない（判断 9）。
# 書き込みの判定（`isWriteRequest`）から外すルートとして、分類の側にも名前を持つ
PROMPT_GET_ROUTE = "GET /holdings/{ticker}/prompt"

# ブラウザでは扱わない書き込み（Worker が 405 の画面「この操作はブラウザでは使えません」を返す）
EXCLUDED_WRITES: frozenset[str] = frozenset({"POST /settings/imports/run"})

_FORM_CONTENT_TYPE = "application/x-www-form-urlencoded"
_UNKNOWN_INSTRUMENT_KEY = ("instrument", "")


@dataclass(frozen=True)
class RouteSpec:
    """書き込みのルート 1 つの分類。`kind` は `describe`・`rebind` の分け方、`pattern` は実際のパスの照合。"""

    policy: Policy
    kind: str
    pattern: re.Pattern[str]


def _spec(template: str, policy: Policy, kind: str) -> tuple[str, RouteSpec]:
    """`POST /holdings/{ticker}/earnings` の形の鍵から、パスを照合する正規表現を作る。"""
    path = template.split(" ", 1)[1]
    regex = re.sub(r"\{(\w+)\}", r"(?P<\1>[^/]+)", re.escape(path).replace(r"\{", "{").replace(r"\}", "}"))
    return template, RouteSpec(policy=policy, kind=kind, pattern=re.compile(f"^{regex}$"))


# 書き込みのルートの分類（計画 Task 3 の表。鍵は「メソッド パスの型」で FastAPI のルートと同じ書き方）
ROUTES: dict[str, RouteSpec] = dict(
    (
        _spec("POST /holdings/{ticker}/earnings", "append", "earnings"),
        _spec("POST /settings/imports/upload", "append", "dividends"),
        _spec("POST /settings/instruments/new/holding", "guarded", "new_holding"),
        _spec("POST /settings/instruments/new/candidate", "guarded", "new_candidate"),
        _spec("POST /settings/instruments/{instrument_id}/edit", "guarded", "edit_instrument"),
        _spec("POST /settings/instruments/{instrument_id}/delete", "guarded", "delete_instrument"),
        _spec("POST /holdings/{ticker}/prompt/{prompt_id}/answers/{service}", "guarded", "answer"),
        _spec("POST /settings/rules/edit", "guarded", "rules"),
        _spec("POST /settings/ai-links/edit", "guarded", "ai_links"),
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
    `rebind` は当て直すときに宛先を最新に引き直す材料（回答ではプロンプトの `symbol`・`kind`・
    `basis_date`〔ISO 文字列〕・`prompt_text`・`facts_json`。それ以外は空）。
    """

    label: str
    policy: Policy
    change: Change
    target_key: str
    base_hash: str
    rebind: dict[str, Any]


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


def target_hash(session: Session, target_key: str) -> str:
    """対象の中身のハッシュ。無い対象は `"absent"`。

    ハッシュに入れるもの: 銘柄は `id`・`created_at`・`updated_at` を除く列／回答は `raw_text` だけ／
    運用ルールは `app_settings` の全行（主キーの順。API キーの列は除く）／3 社のリンクは `ai_service_links` の全行（主キーの順）。
    追記だけの対象（決算日・配当）は判定に使わないので、ハッシュを持たず `"absent"` を返す。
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
            links = session.scalars(select(AiServiceLink).order_by(AiServiceLink.service)).all()
            return _canonical_hash([_row_values(r) for r in links]) if links else ABSENT
        case ["earnings", _] | ["dividends"]:
            return ABSENT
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
    if instrument is None or prompt is None or prompt.instrument_id != instrument.id:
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
        {
            "symbol": prompt.symbol,
            "kind": prompt.kind,
            "basis_date": prompt.basis_date.isoformat(),
            "prompt_text": prompt.prompt_text,
            "facts_json": prompt.facts_json,
        },
    )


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
    match spec.kind:
        case "earnings":
            ticker = params["ticker"]
            return Described(
                f"決算日の入力 {ticker}", spec.policy, "create", _key_text("earnings", ticker), ABSENT, {}
            )
        case "dividends":
            return Described("配当 CSV の取り込み", spec.policy, "create", _key_text("dividends"), ABSENT, {})
        case "new_holding" | "new_candidate":
            ticker = _ticker_from_new_form(spec.kind, content_type, body)
            head = "保有の登録" if spec.kind == "new_holding" else "候補の登録"
            return _describe_instrument(session, spec, ticker, head, "create")
        case "edit_instrument" | "delete_instrument":
            instrument_id = _safe_id(params["instrument_id"])
            row = session.get(Instrument, instrument_id) if instrument_id is not None else None
            head = "銘柄の編集" if spec.kind == "edit_instrument" else "銘柄の削除"
            return _describe_instrument(session, spec, row.ticker if row is not None else "", head, "edit")
        case "answer":
            return _describe_answer(session, spec, params)
        case "rules":
            key = _key_text("settings", "rules")
            return Described("運用ルールの編集", spec.policy, "edit", key, target_hash(session, key), {})
        case "ai_links":
            key = _key_text("settings", "ai-links")
            return Described("3 社のリンクの編集", spec.policy, "edit", key, target_hash(session, key), {})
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
        return Described("乗換の判定", policy, "create", _key_text(kind), ABSENT, {})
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
        case "answer":
            return _rebind_answer(session, params, parts, rebind)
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
            prompt_text = str(rebind["prompt_text"])
            if hashlib.sha256(prompt_text.encode("utf-8")).hexdigest() != prompt_sha256:
                return None  # 記録が壊れている。鍵と違うプロンプトを足さない
            stored = ensure_prompt(
                session,
                instrument_id=instrument.id,
                symbol=str(rebind["symbol"]),
                kind=kind,
                basis_date=date.fromisoformat(str(rebind["basis_date"])),
                prompt_text=prompt_text,
                facts_json=str(rebind["facts_json"]),
                now=datetime.now(UTC),
            )
        except (KeyError, ValueError):
            return None
        prompt_id = stored.id
    else:
        prompt_id = prompt.id
    return f"/holdings/{ticker}/prompt/{prompt_id}/answers/{service}"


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
