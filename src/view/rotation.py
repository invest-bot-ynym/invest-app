"""ホームの ROTATION カードの組み立て（設計 6章・9-8。計画 Task 9）。

保有詳細画面と決算日フォームは別の作業単位（後続タスク）。ここではホームに
出す1枚のカード（`RotationCardView`）だけを扱う。計算はすべて上流
（`src.market.rotation_run` が保存した `RotationSnapshot`）で終わっており、
ここでは文字列と記号への詰め替えだけを行う。数値の書式は `src.view.format`・
状態表示は `src.view.badge` を必ず通す（他の view と同じ約束）。

命令形・行動指示ラベルは出さない（Global Constraints）。色だけで状態を
示さないため、すべての行に `StatusBadge`（記号 ▲ － ! ▼ ?）を付ける。
"""

import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from src.storage.instruments_repo import StoredInstrument
from src.storage.models import RotationSnapshot
from src.view import format as fmt
from src.view.badge import Status, StatusBadge

MICROS_PER_DOLLAR = Decimal(1_000_000)
CENTS_PER_DOLLAR = Decimal(100)
HUNDRED = Decimal(100)

UNJUDGED_TEXT = "未判定（rotation 未実行）"
MISSING_LABEL = "算出不能"
# さかのぼって作った判定の印（記号を付ける。色だけで示さない）
BACKFILLED_TEXT = "↩ さかのぼって作った判定（取得単価・決算日・設定は今の値）"

# protection_stage_max（`ProtectionStage` のメンバー名）→ 記号。
# NORMAL・PROTECTION_READY は － 、ACTIVE_PROTECTION・TRAILING_PROTECTION は !（9-8・6章）
PROTECTION_STATUS: dict[str, Status] = {
    "NORMAL": Status.UNCHANGED,
    "PROTECTION_READY": Status.UNCHANGED,
    "ACTIVE_PROTECTION": Status.CAUTION,
    "TRAILING_PROTECTION": Status.CAUTION,
}

# trend_health（`TrendHealth` の値）→ 記号。NORMAL － ・WARNING ! ・BROKEN ▼
TREND_HEALTH_STATUS: dict[str, Status] = {
    "NORMAL": Status.UNCHANGED,
    "WARNING": Status.CAUTION,
    "BROKEN": Status.WORSENED,
}

# event_risk（`EventRisk` の値）→ 記号。LOW・MEDIUM は － 、HIGH・EARNINGS_RISK は !
EVENT_RISK_STATUS: dict[str, Status] = {
    "LOW": Status.UNCHANGED,
    "MEDIUM": Status.UNCHANGED,
    "HIGH": Status.CAUTION,
    "EARNINGS_RISK": Status.CAUTION,
}

# state（`RotationState` の値。日本語の状態名そのもの）→ 記号
STATE_STATUS: dict[str, Status] = {
    "撤退条件 成立": Status.WORSENED,
    "利益保護 強化域": Status.CAUTION,
    "保有条件 維持": Status.UNCHANGED,
    "判定不能": Status.MISSING,
}


@dataclass(frozen=True)
class RotationRowView:
    """カードの1行（設計6章）。symbol・色は badge から取る（色だけで示さない）。"""

    label: str
    badge: StatusBadge
    detail: str | None = None


@dataclass(frozen=True)
class RotationCardView:
    """ROTATION カード1枚（設計6章・9-8）。

    判定履歴が無ければ `rows`・`state_badge` は空で、`unjudged_text` だけを出す
    （「未判定（rotation 未実行）」。9-8章）。
    """

    ticker: str
    detail_href: str
    evaluation_date_text: str | None = None
    unjudged_text: str | None = None
    rows: tuple[RotationRowView, ...] = ()
    state_badge: StatusBadge | None = None
    state_detail: str | None = None
    held_badge: StatusBadge | None = None
    backfilled_text: str | None = None


def held_badge(held_since: date | None) -> StatusBadge | None:
    """判定の保留の知らせ（`? <日付> から判定を保留しています（日足が取れていません）`）。無ければ None。"""
    if held_since is None:
        return None
    return StatusBadge(
        Status.MISSING, f"{fmt.ymd(held_since)} から判定を保留しています（日足が取れていません）"
    )


def _gain_row(snapshot: RotationSnapshot) -> RotationRowView:
    """含み益（close_micros と average_cost_cents から算出。設計6章）。

    平均取得単価が未入力（または 0 で率が定義できない）ときだけ「? 取得単価未入力」にする。
    それ以外の入力欠損はこの列には無い（close は必須列）ので、他の「算出不能」は起きない。
    """
    if snapshot.average_cost_cents is None or snapshot.average_cost_cents == 0:
        return RotationRowView("含み益", StatusBadge(Status.MISSING, "取得単価未入力"))
    close = Decimal(snapshot.close_micros) / MICROS_PER_DOLLAR
    cost = Decimal(snapshot.average_cost_cents) / CENTS_PER_DOLLAR
    ratio = (close / cost - 1) * HUNDRED
    if ratio > 0:
        status = Status.IMPROVED
    elif ratio < 0:
        status = Status.WORSENED
    else:
        status = Status.UNCHANGED
    return RotationRowView("含み益", StatusBadge(status, fmt.signed_percent(ratio)))


def _protection_row(snapshot: RotationSnapshot) -> RotationRowView:
    name = snapshot.protection_stage_max
    if name is None:
        return RotationRowView("利益保護", StatusBadge(Status.MISSING, MISSING_LABEL))
    status = PROTECTION_STATUS.get(name, Status.MISSING)
    return RotationRowView("利益保護", StatusBadge(status, name))


def _trend_row(snapshot: RotationSnapshot) -> RotationRowView:
    detail = snapshot.trend_stage if snapshot.trend_stage is not None else "判定不能"
    health = snapshot.trend_health
    if health is None:
        return RotationRowView(
            "Trend", StatusBadge(Status.MISSING, MISSING_LABEL), detail
        )
    status = TREND_HEALTH_STATUS.get(health, Status.MISSING)
    return RotationRowView("Trend", StatusBadge(status, health), detail)


def _stop_detail(evidence: object) -> str:
    """逆指値候補の補足（推定確保 % または「取得単価未入力」）。"""
    stop_evidence = evidence.get("stop") if isinstance(evidence, dict) else None
    pct_vs_cost = (
        stop_evidence.get("pct_vs_cost") if isinstance(stop_evidence, dict) else None
    )
    if pct_vs_cost is None:
        return "（取得単価未入力）"
    pct = Decimal(str(pct_vs_cost)) * HUNDRED
    return f"（推定確保 {fmt.signed_percent(pct)}）"


def _stop_row(snapshot: RotationSnapshot, evidence: object) -> RotationRowView:
    if snapshot.stop_price_micros is None:
        return RotationRowView("逆指値候補", StatusBadge(Status.MISSING, MISSING_LABEL))
    price = Decimal(snapshot.stop_price_micros) / MICROS_PER_DOLLAR
    # 逆指値の価格そのものは良し悪しの判定ではない（撤退条件の判定は状態行が担う）ので
    # 記号は中立の － を使う。値が無いときだけ ? にする
    return RotationRowView(
        "逆指値候補",
        StatusBadge(Status.UNCHANGED, fmt.money(price)),
        _stop_detail(evidence),
    )


def _event_risk_row(snapshot: RotationSnapshot, evidence: object) -> RotationRowView:
    risk = snapshot.event_risk
    if risk is None:
        return RotationRowView("Event Risk", StatusBadge(Status.MISSING, "決算日未入力"))
    status = EVENT_RISK_STATUS.get(risk, Status.MISSING)
    days = evidence.get("earnings_days") if isinstance(evidence, dict) else None
    detail = f"（決算まで{days}営業日・確定（手入力））" if days is not None else None
    return RotationRowView("Event Risk", StatusBadge(status, risk), detail)


def state_badge(state: str) -> StatusBadge:
    status = STATE_STATUS.get(state, Status.MISSING)
    return StatusBadge(status, state)


def state_detail_text(snapshot: RotationSnapshot) -> str | None:
    """理由コード（reasons）と未評価の部品（unevaluated）を並べる（3-3・3-2章）。"""
    reasons = json.loads(snapshot.reasons)
    unevaluated = json.loads(snapshot.unevaluated)
    parts: list[str] = []
    if reasons:
        parts.append("・".join(reasons))
    if unevaluated:
        parts.append(f"未評価: {'・'.join(unevaluated)}")
    return "／".join(parts) if parts else None


def build_rotation_card(
    instrument: StoredInstrument,
    snapshot: RotationSnapshot | None,
    *,
    held_since: date | None = None,
) -> RotationCardView:
    """1銘柄ぶんの ROTATION カードを組み立てる（設計6章・9-8）。

    `snapshot` が `None`（判定履歴が無い）ときは「未判定（rotation 未実行）」だけを出す。
    `held_since` は、判定を保留している最初の取引日（P3 Task 2。無ければ `None`）。
    """
    detail_href = f"/holdings/{instrument.ticker}"
    if snapshot is None:
        return RotationCardView(
            ticker=instrument.ticker,
            detail_href=detail_href,
            unjudged_text=UNJUDGED_TEXT,
            held_badge=held_badge(held_since),
        )

    evidence = json.loads(snapshot.evidence)
    rows = (
        _gain_row(snapshot),
        _protection_row(snapshot),
        _trend_row(snapshot),
        _stop_row(snapshot, evidence),
        _event_risk_row(snapshot, evidence),
    )
    return RotationCardView(
        ticker=instrument.ticker,
        detail_href=detail_href,
        evaluation_date_text=fmt.ymd(snapshot.evaluation_date),
        rows=rows,
        state_badge=state_badge(snapshot.state),
        state_detail=state_detail_text(snapshot),
        held_badge=held_badge(held_since),
        backfilled_text=BACKFILLED_TEXT if snapshot.backfilled else None,
    )
