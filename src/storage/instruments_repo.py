"""登録銘柄の読み書き。Decimal 文字列・セント整数・naive UTC の変換はここだけ。"""

from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from src.domain.rule_changes import InstrumentRuleState, instrument_rule_changes
from src.domain.types import (
    Classification,
    EntryPriceSource,
    InstrumentStatus,
    SatelliteStrategy,
    SecurityKind,
)
from src.storage.models import (
    AnalysisAnswer,
    AnalysisPrompt,
    EarningsDate,
    Instrument,
    RotationSnapshot,
)
from src.storage.rule_changes_repo import add_rule_changes

_MICROS = Decimal("1000000")


@dataclass(frozen=True)
class StoredInstrument:
    """リポジトリが返す1銘柄。ドメイン型（Holding / Candidate）への写像は
    実データ化機能で行う（instruments 仕様 2章）。"""

    id: int
    ticker: str
    name: str
    kind: SecurityKind
    classification: Classification
    # サテライトのときだけ値を持つ。CHECK 制約が DB 側でも守っている
    strategy: SatelliteStrategy | None
    status: InstrumentStatus
    # 買った日・1 株の買値（マイクロ単位の整数）・買値の出どころ。候補は 3 つとも None
    entry_date: date | None
    entry_price_micros: int | None
    entry_price_source: EntryPriceSource | None
    # 投資理由・継続条件・見直し条件・売却理由（自由文・任意。4a）。空文字は無く、
    # 未記入は None（リポジトリが空文字を None に正規化して保存する）
    thesis: str | None = None
    hold_conditions: str | None = None
    review_conditions: str | None = None
    exit_reasons: str | None = None


def _now_naive_utc(now: datetime | None) -> datetime:
    """naive は UTC とみなす（settings_repo と同じ規約）。"""
    aware = now or datetime.now(UTC)
    if aware.tzinfo is None:
        return aware
    return aware.astimezone(UTC).replace(tzinfo=None)


def _to_stored(row: Instrument) -> StoredInstrument:
    return StoredInstrument(
        id=row.id,
        ticker=row.ticker,
        name=row.name,
        kind=SecurityKind(row.kind),
        classification=Classification(row.classification),
        strategy=(
            SatelliteStrategy(row.strategy) if row.strategy is not None else None
        ),
        status=InstrumentStatus(row.status),
        entry_date=row.entry_date,
        entry_price_micros=row.entry_price_micros,
        entry_price_source=(
            EntryPriceSource(row.entry_price_source)
            if row.entry_price_source is not None
            else None
        ),
        thesis=row.thesis,
        hold_conditions=row.hold_conditions,
        review_conditions=row.review_conditions,
        exit_reasons=row.exit_reasons,
    )


def _normalize_note(value: str | None) -> str | None:
    """空文字・空白だけは None に正規化する（設計 2026-09-25 3-2）。

    None か strip() が空なら None、それ以外は元の値をそのまま返す
    （前後の空白を削ってしまわない）。
    """
    if value is None or not value.strip():
        return None
    return value


def _entry_columns(
    status: InstrumentStatus,
    entry_date: date | None,
    entry_price: Decimal | None,
    entry_price_source: EntryPriceSource | None,
) -> tuple[date | None, int | None, str | None]:
    # 候補は買った日・買値を持たない。渡されても保存しない
    if status is InstrumentStatus.CANDIDATE:
        return None, None, None
    if entry_price is None:
        # 買値の無い行は出どころも持たない（CHECK: 買値と出どころは両方あるか両方 NULL）
        return entry_date, None, None
    if entry_price_source is None:
        raise ValueError("買値には出どころ（entry_price_source）が要る")
    # ⚠ 有限性を先に見る。Decimal("NaN").as_tuple().exponent は int ではなく
    # "n" を返すため、桁数の判定を先に置くと TypeError で落ちて「拒否」にならない
    if not entry_price.is_finite():
        raise ValueError(f"買値が有限の数値ではありません: {entry_price}")
    # マイクロ未満は黙って切り捨てない（is_finite() 済みなので exponent は int）
    if -int(entry_price.as_tuple().exponent) > 6:
        raise ValueError(f"買値は小数第 6 位まで: {entry_price}")
    micros = int(entry_price * _MICROS)
    if micros <= 0:
        raise ValueError(f"買値は正の数: {entry_price}")
    return entry_date, micros, entry_price_source.value


def list_instruments(session: Session) -> tuple[StoredInstrument, ...]:
    """登録順（id 昇順）で全件返す。"""
    rows = session.scalars(select(Instrument).order_by(Instrument.id)).all()
    return tuple(_to_stored(row) for row in rows)


def get_instrument(session: Session, instrument_id: int) -> StoredInstrument | None:
    row = session.get(Instrument, instrument_id)
    return _to_stored(row) if row is not None else None


def ticker_exists(
    session: Session, ticker: str, exclude_id: int | None = None
) -> bool:
    """重複チェック。編集時は自分自身を除外する（UNIQUE 制約は最後の防壁）。"""
    query = select(Instrument.id).where(Instrument.ticker == ticker)
    if exclude_id is not None:
        query = query.where(Instrument.id != exclude_id)
    return session.scalars(query).first() is not None


def create_instrument(
    session: Session,
    *,
    ticker: str,
    name: str,
    kind: SecurityKind,
    classification: Classification,
    status: InstrumentStatus,
    strategy: SatelliteStrategy | None = None,
    entry_date: date | None = None,
    entry_price: Decimal | None = None,
    entry_price_source: EntryPriceSource | None = None,
    thesis: str | None = None,
    hold_conditions: str | None = None,
    review_conditions: str | None = None,
    exit_reasons: str | None = None,
    now: datetime | None = None,
) -> int:
    entry_date_value, entry_micros, entry_source = _entry_columns(
        status, entry_date, entry_price, entry_price_source
    )
    stamp = _now_naive_utc(now)
    row = Instrument(
        ticker=ticker,
        name=name,
        kind=kind.value,
        classification=classification.value,
        strategy=strategy.value if strategy is not None else None,
        status=status.value,
        entry_date=entry_date_value,
        entry_price_micros=entry_micros,
        entry_price_source=entry_source,
        created_at=stamp,
        updated_at=stamp,
        thesis=_normalize_note(thesis),
        hold_conditions=_normalize_note(hold_conditions),
        review_conditions=_normalize_note(review_conditions),
        exit_reasons=_normalize_note(exit_reasons),
    )
    session.add(row)
    session.commit()
    return row.id


def update_instrument(
    session: Session,
    instrument_id: int,
    *,
    ticker: str,
    name: str,
    kind: SecurityKind,
    classification: Classification,
    strategy: SatelliteStrategy | None = None,
    entry_date: date | None = None,
    entry_price: Decimal | None = None,
    entry_price_source: EntryPriceSource | None = None,
    thesis: str | None = None,
    hold_conditions: str | None = None,
    review_conditions: str | None = None,
    exit_reasons: str | None = None,
    reason: str | None = None,
    now: datetime | None = None,
) -> None:
    """status は変更しない（昇格 UI は今回作らない。仕様 8章）。

    区分・戦略が変わったら記録を積む。上限を動かす変更は原本がどこにも
    無いので、残さなければ消える（設計書 1章）。

    4欄（thesis 等）は渡した値で常に上書きする（省略時に変更しないのではない）。
    フォームは常に4欄を送るため、空文字は `_normalize_note` が None に正規化する。
    """
    row = session.get(Instrument, instrument_id)
    if row is None:
        raise ValueError(f"instrument {instrument_id} は存在しない")
    entry_date_value, entry_micros, entry_source = _entry_columns(
        InstrumentStatus(row.status), entry_date, entry_price, entry_price_source
    )
    # 代入より前に旧値を控える。row は生きた ORM オブジェクトなので、
    # 代入した後では旧値が取れず、差分が黙って0件になる（設計書 6-1）
    before = InstrumentRuleState(
        classification=Classification(row.classification),
        strategy=(
            None if row.strategy is None else SatelliteStrategy(row.strategy)
        ),
    )
    stamp = _now_naive_utc(now)
    row.ticker = ticker
    row.name = name
    row.kind = kind.value
    row.classification = classification.value
    row.strategy = strategy.value if strategy is not None else None
    row.entry_date = entry_date_value
    row.entry_price_micros = entry_micros
    row.entry_price_source = entry_source
    row.thesis = _normalize_note(thesis)
    row.hold_conditions = _normalize_note(hold_conditions)
    row.review_conditions = _normalize_note(review_conditions)
    row.exit_reasons = _normalize_note(exit_reasons)
    row.updated_at = stamp
    add_rule_changes(
        session,
        instrument_rule_changes(
            before,
            InstrumentRuleState(classification=classification, strategy=strategy),
            instrument_id=row.id,
            symbol=ticker,
            reason=reason,
        ),
        occurred_at=stamp,
    )
    session.commit()


def delete_instrument(session: Session, instrument_id: int) -> None:
    row = session.get(Instrument, instrument_id)
    if row is None:
        raise ValueError(f"instrument {instrument_id} は存在しない")
    # SQLite の外部キーは有効にしていない（`PRAGMA foreign_keys` が無い）ので
    # モデルの ondelete="CASCADE" は効かない。ここで明示的に消す。
    # `instruments.id` は AUTOINCREMENT でもなく使い回されうるので、残すと
    # 同じ id で登録し直した銘柄が前の保有期間の判定履歴（最高到達段階・
    # 逆指値の前回値）を引き継いでしまう（rotation 設計 9-4）。
    session.execute(
        delete(RotationSnapshot).where(RotationSnapshot.instrument_id == instrument_id)
    )
    session.execute(
        delete(EarningsDate).where(EarningsDate.instrument_id == instrument_id)
    )
    # 4b: AI プロンプト・回答も同じ理由で明示的に消す（4b 設計 B2 の FK は
    # SQLite 上は効かない）。回答はプロンプト経由の間接参照なので、先に
    # 回答をプロンプト id の集合で絞って消してから、プロンプト本体を消す
    prompt_ids = select(AnalysisPrompt.id).where(
        AnalysisPrompt.instrument_id == instrument_id
    )
    session.execute(delete(AnalysisAnswer).where(AnalysisAnswer.prompt_id.in_(prompt_ids)))
    session.execute(
        delete(AnalysisPrompt).where(AnalysisPrompt.instrument_id == instrument_id)
    )
    session.delete(row)
    session.commit()
