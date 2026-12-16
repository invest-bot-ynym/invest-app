"""乗換戦略の保有ごとに R1〜R5・判定層を実行し、判定履歴へ保存する。

（rotation 設計 `docs/specs/2026-09-23-rotation-decision-design.md` 9-4・9-6・9-7。
計画 `docs/plans/2026-09-24-3c6-rotation-mvp.md` Task 8）

**書くのは CLI `python -m src.market.cli rotation` だけ（G4）。** 画面の GET では書かない。
対象は区分が戦略運用（`SATELLITE`）・戦略が乗換（`ROTATION`）・状態が保有中（`HOLDING`）の
銘柄で、`ticker` を最新の完了した価格 run の選定行と結ぶ。結べない保有は保存せず
`RotationRunSummary.skipped` に理由つきで数える。

値はすべて `Fraction` のまま計算し、丸めは保存単位（マイクロ・小数第6位の文字列）への
変換のときだけ行う。
"""

import json
from collections import Counter
from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass, field, fields
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from fractions import Fraction

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.domain.money import to_cents
from src.domain.types import Classification, InstrumentStatus, SatelliteStrategy
from src.market import us_market_calendar
from src.market.technical_inputs import (
    TechnicalInputs,
    benchmark_dates,
    has_splits_bar,
    latest_completed_price_run,
    splits_bars_through,
    technical_inputs_for_latest_run,
)
from src.scoring.price_structure import DailyBar
from src.scoring.rotation_decision import decide
from src.scoring.rotation_parts import (
    ProtectionStage,
    ProtectionThresholds,
    business_days_until,
    event_risk,
    held_stage,
    protection_stage,
    trend_health,
    unrealized_gain,
)
from src.scoring.stop_candidate import StopCandidate, stop_candidate
from src.scoring.trend_stage import Condition, TrendAssessment, assess_trend_stage
from src.storage.earnings_dates_repo import latest_earnings_date
from src.storage.instruments_repo import StoredInstrument, list_instruments
from src.storage.models import (
    PriceBar,
    PriceFetchRun,
    PriceSelection,
    RotationSnapshot,
    Security,
)
from src.storage.rotation_snapshots_repo import (
    SnapshotRow,
    last_snapshot_date,
    previous_period_values,
    save_snapshot,
)
from src.storage.settings_repo import load_settings

DEFINITION_VERSION = "rotation-mvp-1"

# 価格 run の選定行に居ない保有（ticker で結べない）の skip 理由
REASON_NOT_IN_PRICE_RUN = "価格の取得対象外"

# 1 回の契機で 1 銘柄に保存する取引日の上限（続きは次の契機。判断 11）
MAX_DAYS_PER_INSTRUMENT = 30
# 保留を解くのに要る日足の本数の下限と上限（上限は Twelve Data の 1 回の上限）
MIN_BARS = 300
MAX_BARS = 5000

_MICROS_PER_DOLLAR = 1_000_000


@dataclass(frozen=True)
class RotationRunSummary:
    """`rotation` コマンドの出力（件数だけ。実データの数値は含めない）。"""

    price_run_id: int
    evaluation_date: date
    saved: int
    skipped: Mapping[str, int]  # 理由 → 件数
    states: Mapping[str, int]  # 状態名 → 件数
    held: int = 0  # 判定を保留している銘柄の数（さかのぼりで足が欠けた）
    replaced: int = 0  # 最新の取引日の判定を、結果が変わったので置き換えた件数


@dataclass(frozen=True)
class BackfillSummary:
    """さかのぼりの結果（判断 11）。

    `held` は 銘柄 → 保留が始まった取引日。`needed_bars` は保留を解くのに要る日足の本数。
    `more` は 1 銘柄 30 取引日の上限で切り上げた銘柄があること。`price_run_id`・`skipped`・`states` は
    CLI の件数の表示用（既定値つき）。
    """

    saved: int
    latest_trading_day: date | None
    held: Mapping[str, date]
    needed_bars: int
    more: bool
    replaced: int = 0  # 最新の取引日の判定を、結果が変わったので置き換えた件数（`saved` には数えない）
    price_run_id: int = 0
    skipped: Mapping[str, int] = field(default_factory=dict)
    states: Mapping[str, int] = field(default_factory=dict)


def _dollars(micros: int) -> Fraction:
    return Fraction(micros, _MICROS_PER_DOLLAR)


def _to_micros(value: Fraction) -> int:
    return round(value * _MICROS_PER_DOLLAR)


def _to_daily_bars(bars: list[PriceBar]) -> list[DailyBar]:
    return [
        DailyBar(
            bar_date=bar.bar_date,
            high=_dollars(bar.high_micros),
            low=_dollars(bar.low_micros),
            close=_dollars(bar.close_micros),
            volume=bar.volume,
        )
        for bar in bars
    ]


def _fraction_str6(value: Fraction | None) -> str | None:
    """小数第6位までの文字列（9-7章の保存規約）。丸めは表示・保存だけ。"""
    if value is None:
        return None
    quotient = Decimal(value.numerator) / Decimal(value.denominator)
    return str(quotient.quantize(Decimal("0.000001")))


def _materials_evidence(materials: Mapping[str, Condition]) -> dict[str, str]:
    return {name: condition.value for name, condition in materials.items()}


def _stop_evidence(stop: StopCandidate | None) -> dict[str, str | None] | None:
    if stop is None:
        return None
    return {
        "basis": stop.basis,
        "pct_from_close": _fraction_str6(stop.pct_from_close),
        "pct_vs_cost": _fraction_str6(stop.pct_vs_cost),
    }


def _build_evidence(
    trend: TrendAssessment, *, stop: StopCandidate | None, earnings_days: int | None
) -> dict[str, object]:
    return {
        "materials": _materials_evidence(trend.materials),
        "trend_missing": list(trend.missing),
        "start_date": trend.start_date.isoformat() if trend.start_date is not None else None,
        "weeks_since_start": trend.weeks_since_start,
        "gain_from_start": _fraction_str6(trend.gain_from_start),
        "overheat": _fraction_str6(trend.overheat),
        "stop": _stop_evidence(stop),
        "earnings_days": earnings_days,
    }


def _rotation_holdings(session: Session) -> list[StoredInstrument]:
    return [
        instrument
        for instrument in list_instruments(session)
        if instrument.classification is Classification.SATELLITE
        and instrument.strategy is SatelliteStrategy.ROTATION
        and instrument.status is InstrumentStatus.HOLDING
    ]


def _usable_security_id(session: Session, run_id: int, ticker: str) -> int | None:
    """価格 run の選定行（selected）と結べて ETF でない銘柄の security_id。結べなければ None。"""
    selection = session.scalars(
        select(PriceSelection).where(
            PriceSelection.price_run_id == run_id,
            PriceSelection.symbol == ticker,
            PriceSelection.basis != "benchmark",
            PriceSelection.status == "selected",
            PriceSelection.security_id.is_not(None),
        )
    ).first()
    if selection is None or selection.security_id is None:
        return None
    security = session.get(Security, selection.security_id)
    if security is None or security.is_etf:
        return None
    return security.id


def evaluate_rotation_day(
    session: Session,
    *,
    evaluation_date: date,
    backfilled: bool,
    instrument_ids: Collection[int] | None = None,
    now: datetime | None = None,
    replace_only_if_changed: bool = False,
) -> RotationRunSummary:
    """乗換戦略の保有に、指定した取引日の R1〜R5・判定層を回し、判定履歴を保存する（9-4・9-7章）。

    `instrument_ids` を渡すとその銘柄だけにする。前回値は評価日がその日より前の判定だけから読む
    （判断 11）。SPY にその日の足が無ければ `ValueError`（さかのぼりは、呼ぶ前に足の有無を確かめて
    保留にする）。最新の完了した価格 run が無い・完了していないときも `ValueError` をそのまま上げる
    （`technical_inputs.latest_completed_price_run` の規則）。
    """
    price_run = latest_completed_price_run(session)

    settings = load_settings(session)
    thresholds = ProtectionThresholds(
        ready_pct=settings.protection_ready_pct,
        active_pct=settings.protection_active_pct,
        trailing_pct=settings.protection_trailing_pct,
    )

    holdings = [
        instrument
        for instrument in _rotation_holdings(session)
        if instrument_ids is None or instrument.id in instrument_ids
    ]

    skipped: Counter[str] = Counter()
    states: Counter[str] = Counter()
    saved = 0
    replaced = 0

    for instrument in holdings:
        technical: TechnicalInputs | None = None
        security_id = _usable_security_id(session, price_run.id, instrument.ticker)
        if security_id is not None:
            technical_run = technical_inputs_for_latest_run(
                session, security_id=security_id, evaluation_date=evaluation_date
            )
            technical = next(
                (r for r in technical_run.results if isinstance(r, TechnicalInputs)), None
            )
        if technical is None:
            skipped[REASON_NOT_IN_PRICE_RUN] += 1
            continue

        bars = _to_daily_bars(
            splits_bars_through(session, price_run.id, technical.security_id, evaluation_date)
        )
        trend = assess_trend_stage(bars, rs_1m=technical.rs_pp.get(1))

        cost: Fraction | None = (
            Fraction(instrument.average_cost) if instrument.average_cost is not None else None
        )
        average_cost_cents: int | None = (
            to_cents(instrument.average_cost) if instrument.average_cost is not None else None
        )
        close = technical.close

        prev = previous_period_values(
            session,
            instrument_id=instrument.id,
            average_cost_cents=average_cost_cents,
            definition_version=DEFINITION_VERSION,
            before=evaluation_date,
        )
        previous_max_stage = (
            ProtectionStage(prev.max_stage) if prev.max_stage is not None else None
        )
        previous_max_stop_price = (
            _dollars(prev.max_stop_price_micros)
            if prev.max_stop_price_micros is not None
            else None
        )

        gain = unrealized_gain(close, cost)
        current_stage = protection_stage(gain, thresholds)
        held = held_stage(current_stage, previous_max_stage)

        stop = stop_candidate(
            bars,
            stage=held if held is not None else ProtectionStage.NORMAL,
            average_cost=cost,
            previous_max=previous_max_stop_price,
        )

        earnings = latest_earnings_date(session, instrument.id)
        days = business_days_until(evaluation_date, earnings) if earnings is not None else None
        r5 = event_risk(days, settings.earnings_risk_days)
        health = trend_health(trend.stage)

        decision = decide(held, health, r5)

        evidence = _build_evidence(trend, stop=stop, earnings_days=days)

        row = SnapshotRow(
            instrument_id=instrument.id,
            symbol=instrument.ticker,
            evaluation_date=evaluation_date,
            average_cost_cents=average_cost_cents,
            close_micros=_to_micros(close),
            definition_version=DEFINITION_VERSION,
            protection_stage=current_stage.name if current_stage is not None else None,
            protection_stage_max=held.name if held is not None else None,
            trend_stage=trend.stage.value if trend.stage is not None else None,
            trend_health=health.value if health is not None else None,
            stop_price_micros=_to_micros(stop.price) if stop is not None else None,
            stop_basis=stop.basis if stop is not None else None,
            event_risk=r5.value if r5 is not None else None,
            earnings_date=earnings,
            state=decision.state.value,
            reasons=json.dumps(list(decision.reasons), ensure_ascii=False),
            unevaluated=json.dumps(list(decision.unevaluated), ensure_ascii=False),
            evidence=json.dumps(evidence, ensure_ascii=False),
            backfilled=backfilled,
        )
        if replace_only_if_changed:
            existing = session.scalars(
                select(RotationSnapshot).where(
                    RotationSnapshot.instrument_id == instrument.id,
                    RotationSnapshot.evaluation_date == evaluation_date,
                )
            ).first()
            if existing is not None:
                if _same_content(existing, row):
                    continue  # 結果が同じなら書かない（2 台目が同じ日に開いても書かない）
                save_snapshot(session, row, now=now)
                replaced += 1
                states[decision.state.value] += 1
                continue
        save_snapshot(session, row, now=now)
        saved += 1
        states[decision.state.value] += 1

    return RotationRunSummary(
        price_run_id=price_run.id,
        evaluation_date=evaluation_date,
        saved=saved,
        skipped=dict(skipped),
        states=dict(states),
        replaced=replaced,
    )


def _same_content(existing: RotationSnapshot, row: SnapshotRow) -> bool:
    """保存する列（`id`・`created_at` を除く全部。`backfilled` を含む）が保存済みの行と全部同じか。"""
    return all(getattr(existing, f.name) == getattr(row, f.name) for f in fields(row))


def _naive_utc(now: datetime | None) -> datetime:
    """naive は UTC とみなす（rotation_snapshots_repo と同じ規約）。"""
    aware = now or datetime.now(UTC)
    if aware.tzinfo is None:
        return aware
    return aware.astimezone(UTC).replace(tzinfo=None)


def _is_latest_done(
    session: Session, run_id: int, security_id: int, last: date | None, latest: date
) -> bool:
    """最新の取引日 `latest` の判定が既にあり、その日の足もある（計算し直しの対象）か。"""
    return last == latest and has_splits_bar(session, run_id, security_id, latest)


def _unsaved_days(
    session: Session,
    run_id: int,
    bench_dates: frozenset[date],
    security_id: int,
    last: date | None,
    latest: date,
) -> Iterator[tuple[date, bool]]:
    """まだ保存していない取引日を古い順に、（日, その日の足がそろっているか）で出す。

    開始日は最後の判定の翌取引日（判定が無ければ `latest` だけ）。取引日は規則（`us_market_calendar`）で決め、
    日足の日付からは決めない。足がそろっている＝その日の SPY の足と銘柄の `splits` の足がある。
    `backfill_rotation`（保存する）と `pending_backfill`（読むだけ）が、同じこの手順で日をたどる。
    """
    days = (latest,) if last is None else us_market_calendar.trading_days(last, latest)
    for day in days:
        yield day, day in bench_dates and has_splits_bar(session, run_id, security_id, day)


def backfill_rotation(session: Session, *, now: datetime | None = None) -> BackfillSummary:
    """開かなかった日の判定を、銘柄ごとに古い順に 1 日ずつ埋める（判断 11。M4）。

    順（これ以外の順で保存しない）:
    1. 最新の完了した価格 run の基準の取引日（SPY の最新の足の日）を `L` とする
    2. 銘柄ごとに、開始日＝最後の判定の翌取引日（判定が無ければ `L` だけ）
    3. 取引日の規則（`us_market_calendar`）で開始日から `L` までを古い順にたどる。
       その日の SPY の足が無ければその日から保留して終わる／銘柄の `splits` の足が無ければ
       その銘柄をその日から保留する／両方あれば 1 日ぶんを保存する。1 銘柄 30 日ぶんを保存したら
       その銘柄は切り上げる（`more`）
    4. 足が無い理由は区別しない。取り直す本数は `needed_bars` に返す（取り直すかは Task 9）

    取引日は日足の日付からは決めない（欠けた日を推定で飛ばすと、欠けを飛ばした判定が確定するため）。
    最新の完了した価格 run が無い・SPY の足が無いときは `ValueError`。
    """
    price_run = latest_completed_price_run(session)
    bench_dates = frozenset(benchmark_dates(session, price_run.id))
    latest = max(bench_dates)

    saved = 0
    replaced = 0
    more = False
    held: dict[str, date] = {}
    skipped: Counter[str] = Counter()
    states: Counter[str] = Counter()

    for instrument in _rotation_holdings(session):
        security_id = _usable_security_id(session, price_run.id, instrument.ticker)
        if security_id is None:
            skipped[REASON_NOT_IN_PRICE_RUN] += 1
            continue
        last = last_snapshot_date(session, instrument.id)
        if _is_latest_done(session, price_run.id, security_id, last, latest):
            # 最新の取引日の判定が既にある: 計算し直し、結果が変わったときだけ置き換える。
            # 決算日・取得単価・設定を直して流し直した結果を反映するため（過去の日は置き換えない）
            result = evaluate_rotation_day(
                session,
                evaluation_date=latest,
                backfilled=False,
                instrument_ids={instrument.id},
                now=now,
                replace_only_if_changed=True,
            )
            replaced += result.replaced
            states.update(result.states)
            skipped.update(result.skipped)
            continue
        saved_for_instrument = 0
        for day, available in _unsaved_days(
            session, price_run.id, bench_dates, security_id, last, latest
        ):
            if saved_for_instrument >= MAX_DAYS_PER_INSTRUMENT:
                more = True
                break
            if not available:
                held[instrument.ticker] = day
                break
            result = evaluate_rotation_day(
                session,
                evaluation_date=day,
                backfilled=day != latest,
                instrument_ids={instrument.id},
                now=now,
            )
            saved += result.saved
            saved_for_instrument += result.saved
            states.update(result.states)
            skipped.update(result.skipped)

    return BackfillSummary(
        saved=saved,
        latest_trading_day=latest,
        held=held,
        needed_bars=_needed_bars(held, latest, now),
        more=more,
        replaced=replaced,
        price_run_id=price_run.id,
        skipped=dict(skipped),
        states=dict(states),
    )


def _needed_bars(held: Mapping[str, date], latest: date, now: datetime | None) -> int:
    """保留を解くのに要る日足の本数（300 ＋ いちばん古い保留の開始日から今までの取引日の数。上限 5000）。"""
    if not held:
        return MIN_BARS
    oldest = min(held.values())
    through = max(us_market_calendar.expected_bar_date(_naive_utc(now)), latest)
    span = len(us_market_calendar.trading_days(oldest - timedelta(days=1), through))
    return min(MAX_BARS, MIN_BARS + span)


@dataclass(frozen=True)
class PendingBackfill:
    """さかのぼりの保留の見込み（読むだけ。何も保存しない）。

    `held`・`needed_bars` は `backfill_rotation` が今すぐ返す値と同じ（最新の価格 run が完了しているとき。
    新しい run が走っている間は、その手前の完了した run で数える。完了した run が無い・SPY の足が無いときは、
    保留なし・300 本）。`catch_up_bars` は次に作る価格 run の取得本数
    （基準の取引日は `expected_bar_date(now)`）: 最後の判定の翌取引日から数えた取引日の数が 300 以内なら 300、
    それより長く開いていたら、その日まで届く本数（`_needed_bars` と同じ。上限 5000）。
    """

    latest_trading_day: date | None
    held: Mapping[str, date]
    needed_bars: int
    catch_up_bars: int


def pending_backfill(session: Session, *, now: datetime | None = None) -> PendingBackfill:
    """`backfill_rotation` を呼ばずに、今さかのぼりを動かしたとき保留になる銘柄と、要る日足の本数を返す。

    `backfill_rotation` は判定を保存して commit するので、保存してよいか決まる前の判断
    （価格を取り直すか）には使えない。日のたどり方は同じ部品（`_unsaved_days`・`_is_latest_done`）を共有する。
    """
    catch_up = _catch_up_bars(session, now)
    price_run = session.scalars(
        select(PriceFetchRun)
        .where(PriceFetchRun.status == "completed")
        .order_by(PriceFetchRun.id.desc())
        .limit(1)
    ).first()
    if price_run is None:
        return PendingBackfill(None, {}, MIN_BARS, catch_up)
    try:
        bench_dates = frozenset(benchmark_dates(session, price_run.id))
        latest = max(bench_dates)
    except ValueError:
        return PendingBackfill(None, {}, MIN_BARS, catch_up)
    held: dict[str, date] = {}
    for instrument in _rotation_holdings(session):
        security_id = _usable_security_id(session, price_run.id, instrument.ticker)
        if security_id is None:
            continue
        last = last_snapshot_date(session, instrument.id)
        if _is_latest_done(session, price_run.id, security_id, last, latest):
            continue
        for day, available in _unsaved_days(
            session, price_run.id, bench_dates, security_id, last, latest
        ):
            if not available:
                held[instrument.ticker] = day
                break
    return PendingBackfill(latest, held, _needed_bars(held, latest, now), catch_up)


def _catch_up_bars(session: Session, now: datetime | None) -> int:
    expected = us_market_calendar.expected_bar_date(_naive_utc(now))
    behind: dict[str, date] = {}
    for instrument in _rotation_holdings(session):
        first = held_since(session, instrument.id, now=now)
        if first is not None:
            behind[instrument.ticker] = first
    if not behind:
        return MIN_BARS
    span = len(us_market_calendar.trading_days(min(behind.values()) - timedelta(days=1), expected))
    return _needed_bars(behind, expected, now) if span > MIN_BARS else MIN_BARS


def held_since(session: Session, instrument_id: int, *, now: datetime | None = None) -> date | None:
    """画面用（読むだけ）: 最後の判定より後に、足が確定しているはずの取引日があるとき、その最初の日。

    さかのぼりは欠けを飛ばさずその日から保留するので、保存されていない最初の取引日が
    「保留が始まった日」になる。判定が無い銘柄（未判定）・追いついている銘柄は `None`。
    """
    last = last_snapshot_date(session, instrument_id)
    if last is None:
        return None
    pending = us_market_calendar.trading_days(
        last, us_market_calendar.expected_bar_date(_naive_utc(now))
    )
    return pending[0] if pending else None


def evaluate_rotation_holdings(
    session: Session, *, now: datetime | None = None
) -> RotationRunSummary:
    """CLI `rotation` の入口。`backfill_rotation` を呼び、件数の形（`RotationRunSummary`）に直す。"""
    summary = backfill_rotation(session, now=now)
    assert summary.latest_trading_day is not None
    return RotationRunSummary(
        price_run_id=summary.price_run_id,
        evaluation_date=summary.latest_trading_day,
        saved=summary.saved,
        skipped=dict(summary.skipped),
        states=dict(summary.states),
        held=len(summary.held),
        replaced=summary.replaced,
    )
