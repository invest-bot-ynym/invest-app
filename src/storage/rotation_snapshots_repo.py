"""乗換戦略の判定履歴の読み書き（rotation 設計 9-4・9-7。P3 判断 10）。

1行 = 1銘柄 × 1取引日（評価日）。同じ `(instrument_id, evaluation_date)` でもう一度
保存したら置き換える（削除してから追加。screening_scores_repo と同じ作り）。
`backfilled` は、開かなかった日の判定を後から作った行の印。
日時は naive UTC。commit はこの層が行う。

`protection_stage` 列は `ProtectionStage`（`src/scoring/rotation_parts.py` の
`IntEnum`）の**メンバー名の文字列**（例 `"ACTIVE_PROTECTION"`）で持つ。
モデル側の列が `str | None`（大小比較できる型が SQLite に無いため）なので、
大小比較が要る `previous_period_values` の中だけで `ProtectionStage` へ
戻して比較する。
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from src.scoring.rotation_parts import ProtectionStage
from src.storage.models import RotationSnapshot


@dataclass(frozen=True)
class SnapshotRow:
    """保存する1行ぶんの内容。`RotationSnapshot` の列から `id`・`created_at` を除いたもの。"""

    instrument_id: int
    symbol: str
    evaluation_date: date
    average_cost_cents: int | None  # 未入力の保有もありうる（R1 は UNAVAILABLE として扱う）
    close_micros: int
    definition_version: str
    protection_stage: str | None
    protection_stage_max: str | None
    trend_stage: str | None
    trend_health: str | None
    stop_price_micros: int | None
    stop_basis: str | None
    event_risk: str | None
    earnings_date: date | None
    state: str
    reasons: str  # JSON 文字列（解釈は repo 層より上。9-7章）
    unevaluated: str  # JSON 文字列
    evidence: str  # JSON 文字列
    backfilled: bool = False  # 開かなかった日の判定を後から作った行


@dataclass(frozen=True)
class PreviousValues:
    """前回値（同じ保有期間・同じ平均取得単価・同じ定義バージョンの範囲。9-4章）。"""

    max_stage: int | None
    max_stop_price_micros: int | None


def _now_naive_utc(now: datetime | None) -> datetime:
    """naive は UTC とみなす（instruments_repo と同じ規約）。"""
    aware = now or datetime.now(UTC)
    if aware.tzinfo is None:
        return aware
    return aware.astimezone(UTC).replace(tzinfo=None)


def save_snapshot(
    session: Session, row: SnapshotRow, *, now: datetime | None = None
) -> None:
    """判定履歴を1行保存する。同じ `(instrument_id, evaluation_date)` は置き換える（9-7章）。"""
    session.execute(
        delete(RotationSnapshot).where(
            RotationSnapshot.instrument_id == row.instrument_id,
            RotationSnapshot.evaluation_date == row.evaluation_date,
        )
    )
    session.add(
        RotationSnapshot(
            instrument_id=row.instrument_id,
            symbol=row.symbol,
            evaluation_date=row.evaluation_date,
            average_cost_cents=row.average_cost_cents,
            close_micros=row.close_micros,
            definition_version=row.definition_version,
            protection_stage=row.protection_stage,
            protection_stage_max=row.protection_stage_max,
            trend_stage=row.trend_stage,
            trend_health=row.trend_health,
            stop_price_micros=row.stop_price_micros,
            stop_basis=row.stop_basis,
            event_risk=row.event_risk,
            earnings_date=row.earnings_date,
            state=row.state,
            reasons=row.reasons,
            unevaluated=row.unevaluated,
            evidence=row.evidence,
            created_at=_now_naive_utc(now),
            backfilled=row.backfilled,
        )
    )
    session.commit()


def previous_period_values(
    session: Session,
    *,
    instrument_id: int,
    average_cost_cents: int | None,
    definition_version: str,
    before: date,
) -> PreviousValues:
    """最高到達段階と R4 の前回値を読む範囲（9-4章）。

    同じ `instrument_id`・同じ `average_cost_cents`（`None` は `None` 同士）・
    同じ `definition_version` の判定履歴のうち、`evaluation_date` が `before` より
    前の行だけから `protection_stage` の最大（`ProtectionStage` の順序）と
    `stop_price_micros` の最大を返す（その日以後の行は使わない）。
    該当する値を持つ行が無ければ `None`。
    """
    rows = session.scalars(
        select(RotationSnapshot).where(
            RotationSnapshot.instrument_id == instrument_id,
            RotationSnapshot.average_cost_cents == average_cost_cents,
            RotationSnapshot.definition_version == definition_version,
            RotationSnapshot.evaluation_date < before,
        )
    ).all()

    stage_values = [
        ProtectionStage[row.protection_stage].value
        for row in rows
        if row.protection_stage is not None
    ]
    stop_values = [
        row.stop_price_micros for row in rows if row.stop_price_micros is not None
    ]
    return PreviousValues(
        max_stage=max(stage_values) if stage_values else None,
        max_stop_price_micros=max(stop_values) if stop_values else None,
    )


def latest_snapshot(session: Session, instrument_id: int) -> RotationSnapshot | None:
    """最新の判定履歴（`evaluation_date` が最新の行）。"""
    return session.scalars(
        select(RotationSnapshot)
        .where(RotationSnapshot.instrument_id == instrument_id)
        .order_by(RotationSnapshot.evaluation_date.desc())
        .limit(1)
    ).first()


def previous_snapshot(
    session: Session, instrument_id: int, *, before: date
) -> RotationSnapshot | None:
    """`before` より前の評価日のうち、最新の判定履歴（前回からの変化の表示用）。"""
    return session.scalars(
        select(RotationSnapshot)
        .where(
            RotationSnapshot.instrument_id == instrument_id,
            RotationSnapshot.evaluation_date < before,
        )
        .order_by(RotationSnapshot.evaluation_date.desc())
        .limit(1)
    ).first()


def last_snapshot_date(session: Session, instrument_id: int) -> date | None:
    """その銘柄の最後の判定の評価日。判定が無ければ `None`。"""
    return session.scalar(
        select(func.max(RotationSnapshot.evaluation_date)).where(
            RotationSnapshot.instrument_id == instrument_id
        )
    )
