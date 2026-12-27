"""持っている銘柄の合図を取引日ごとに判定し、開かなかった日の分も埋めて、合図の記録を進める。

作り直し② B 部の計画の判断 5〜14・18・28・33、設計 5-1・9 章。
足と材料は `signal_inputs`、1 日の決まりは `src/analysis/signals.py`、記録の進め方は `signal_events.py`。
値は Fraction のまま計算し、丸めるのは保存するマイクロの整数にするときだけ。

書くのは `backfill_signals` だけ（最後に 1 回 commit する）。画面の GET は `current_hold` を使う。
"""

from bisect import bisect_right
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from fractions import Fraction
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.analysis.price_materials import high_since
from src.analysis.segments import Segment
from src.analysis.signal_events import LastEvent, Step, Today, next_step
from src.analysis.signals import (
    PRICE_KINDS,
    RULES_VERSION,
    SELL_KINDS,
    THESIS_MARK,
    Evaluation,
    SignalKind,
    SignalState,
    anniversaries,
    dividend_cut_signal,
    drawdown,
    growth_worse,
    kinds_for,
    no_thesis,
    stop_line,
    thesis_broken,
    thesis_stalled,
    timeout,
    trail_line,
    vti_lag,
)
from src.analysis.thesis_checks import quarters_since
from src.domain.settings_history import close_of, settings_as_of
from src.domain.types import EntryPriceSource, InstrumentStatus, SecurityKind, Settings
from src.market import us_market_calendar
from src.market.day_walk import MAX_DAYS_PER_INSTRUMENT, needed_bars
from src.market.signal_inputs import (
    COMPARE_SYMBOL,
    PriceRun,
    SeriesBars,
    load_bars,
    load_run,
    nearest_on_or_before,
)
from src.market.thesis_inputs import numbers_of
from src.market.us_market_time import to_new_york
from src.storage import signals_repo as repo
from src.storage import theses_repo
from src.storage.instruments_repo import (
    StoredInstrument,
    list_instruments,
    segment_basis,
)
from src.storage.models import CompanyMaterials, DailyEvaluation, Instrument, Security
from src.storage.rule_changes_repo import StoredRuleChange, list_rule_changes
from src.storage.settings_repo import load_settings

# 価格 run に居ない保有の skip の理由
REASON_NOT_COVERED = "株価の対象外"

_MICROS = 1_000_000
_NO_ENTRY_DATE = "買った日"
_NO_ENTRY_BAR = "買った日の株価"
_NO_MATERIALS = "決算のデータ"
_NO_BASIS = "決算期末"
# 仮説の 2 種別（置いた仮説の値と、今の会社の材料を比べる）
_THESIS_KINDS = frozenset({SignalKind.THESIS_BROKEN, SignalKind.THESIS_STALLED})
# 会社の材料に依る種別
_MATERIAL_KINDS = frozenset({SignalKind.GROWTH_WORSE, SignalKind.DIVIDEND_CUT}) | _THESIS_KINDS
# その種別の合図に残す設定値の名前
_SETTING_OF = {
    SignalKind.STOP: "rotation_stop_pct",
    SignalKind.TRAIL: "rotation_trail_pct",
    SignalKind.TIMEOUT: "rotation_timeout_days",
    SignalKind.DRAWDOWN: "multibagger_drawdown_pct",
    SignalKind.GROWTH_WORSE: "multibagger_share_increase_pct",
    SignalKind.VTI_LAG: "multibagger_vti_lag_years",
}


@dataclass(frozen=True)
class BackfillSummary:
    saved: int  # 保存した行の数
    replaced: int  # 最新の日の行を置き換えた数
    latest_trading_day: date | None
    held: Mapping[str, date]  # 足が欠けて止まった銘柄 → 止まった取引日（取り直しで直りうる）
    jumps: Mapping[str, date]  # 株価の飛びで止まった銘柄 → 飛んだ日（取り直しでは直らない）
    skipped: Mapping[str, int]  # 理由 → 件数
    needed_bars: int  # held を解くのに要る本数
    more: bool  # 1 銘柄 30 日の上限で切り上げた


@dataclass(frozen=True)
class PendingBackfill:
    """今さかのぼりを動かしたら足の欠けで止まる銘柄（読むだけ）。"""

    latest_trading_day: date | None
    held: Mapping[str, date]
    needed_bars: int


class HoldKind(StrEnum):
    NO_PRICES = "no_prices"  # 完了した株価の取得がまだ無い
    NOT_COVERED = "not_covered"  # 株価の対象に無い（銘柄の一覧に無いなど）
    BEFORE_ENTRY = "before_entry"  # 持ち始めた日の足がまだ無い（買ったばかり）
    MISSING_BAR = "missing_bar"  # その日の足が無い
    JUMP = "jump"  # 株価が大きく動いた。次の取引日の足で確かめる


@dataclass(frozen=True)
class Hold:
    kind: HoldKind
    day: date | None


@dataclass(frozen=True)
class _Steps:
    """1 銘柄で、これから判定する日と、止まる理由。"""

    days: tuple[date, ...] = ()
    redo: bool = False  # 最新の日の行を判定し直す
    held: date | None = None
    jump: date | None = None
    more: bool = False


@dataclass(frozen=True)
class _Context:
    instrument: StoredInstrument
    bars: SeriesBars
    compare: SeriesBars | None  # VTI
    latest: date
    spy_days: frozenset[date]
    is_etf: bool
    materials: CompanyMaterials | None
    thesis: theses_repo.StoredThesis | None  # multibagger の個別株の、今の仮説
    entry_date: date | None  # 今の枠の起点の日
    value: Fraction | None  # 起点の 1 株の値（value_day の株数の基準）
    value_day: date | None
    # 起点の日の翌取引日から latest まで（持っている日数を数える。日ごとに数え直すと、長い保有で遅い）
    held_days: tuple[date, ...]


@dataclass(frozen=True)
class _Judged:
    """1 日・1 種別の判定と、合図を記録するときに要る値。"""

    evaluation: Evaluation
    occurred_on: date
    settings: Mapping[str, Any]
    level: Fraction | None = None
    basis_key: str = ""
    basis_accepted: datetime | None = None
    change: Fraction | None = None


@dataclass(frozen=True)
class _Day:
    row: repo.StoredEvaluation
    judged: Mapping[SignalKind, _Judged]
    timeout_limit: int


@dataclass(frozen=True)
class _Simulated:
    """初めての判定で、メモリの中だけで進めた合図。"""

    judged: _Judged
    resolved_on: date | None = None


# ---- 読み込み ----


def _naive_utc(now: datetime | None) -> datetime:
    aware = now or datetime.now(UTC)
    if aware.tzinfo is None:
        return aware
    return aware.astimezone(UTC).replace(tzinfo=None)


def _holdings(session: Session) -> list[StoredInstrument]:
    return [i for i in list_instruments(session) if i.status is InstrumentStatus.HOLDING]


def _context(
    session: Session,
    run: PriceRun,
    instrument: StoredInstrument,
    cache: dict[int, SeriesBars],
) -> _Context | None:
    """銘柄の足と材料と起点。価格 run と結べなければ None。"""
    security_id = run.security_ids.get(instrument.ticker)
    if security_id is None:
        return None

    def bars_of(target: int) -> SeriesBars:
        if target not in cache:
            cache[target] = load_bars(session, run.run_id, target)
        return cache[target]

    security = session.get(Security, security_id)
    is_etf = instrument.kind is SecurityKind.ETF or (security is not None and security.is_etf)
    materials = None
    if not is_etf and security is not None and security.cik is not None:
        materials = session.get(CompanyMaterials, security.cik)
    thesis = None
    if instrument.segment is Segment.MULTIBAGGER and not is_etf:
        position_no = theses_repo.thesis_position(instrument)
        thesis = theses_repo.current_thesis(session, instrument.id, position_no)
    compare_id = run.security_ids.get(COMPARE_SYMBOL)
    bars = bars_of(security_id)
    entry_date, micros = segment_basis(instrument)
    # 買った日が無い保有は、値を登録した日のものとみなす（判断 9）
    on = entry_date or to_new_york(instrument.created_at).date()
    return _Context(
        instrument=instrument,
        bars=bars,
        compare=None if compare_id is None else bars_of(compare_id),
        latest=run.latest,
        spy_days=run.spy_days,
        is_etf=is_etf,
        materials=materials,
        thesis=thesis,
        entry_date=entry_date,
        value=None if micros is None else Fraction(micros, _MICROS),
        value_day=nearest_on_or_before(on, bars.ratios),
        held_days=()
        if entry_date is None
        else us_market_calendar.trading_days(entry_date, run.latest),
    )


def _fill_reference_price(session: Session, ctx: _Context, stamp: datetime) -> _Context:
    """買値が空で買った日があるとき、その日の調整なしの終値を買値として保存する（判断 7）。

    買った日（取引日でなければ前の取引日）の足が無ければ入れない（手前の日の終値が、買値として残り続けるため）。
    誤りの足として外した日だけは、手前の日の終値を使う。
    """
    day, bars = ctx.entry_date, ctx.bars
    if ctx.value is not None or day is None or ctx.value_day is None or day > ctx.latest:
        return ctx
    if bars.jump_day is not None and day >= bars.jump_day:
        return ctx
    target = day
    while not us_market_calendar.is_trading_day(target):
        target -= timedelta(days=1)
    if target not in bars.bad_days and target not in bars.ratios:
        return ctx
    row = session.get(Instrument, ctx.instrument.id)
    if row is None or row.entry_price_micros is not None:
        return ctx
    value = bars.raw[ctx.value_day]
    row.entry_price_micros = _micros(value)
    row.entry_price_source = EntryPriceSource.CLOSE_REFERENCE.value
    row.updated_at = stamp
    session.flush()
    return replace(
        ctx,
        value=value,
        instrument=replace(
            ctx.instrument,
            entry_price_micros=row.entry_price_micros,
            entry_price_source=EntryPriceSource.CLOSE_REFERENCE,
        ),
    )


# ---- どの日を判定するか ----


def _available(ctx: _Context, day: date) -> bool:
    """SPY・分割調整・調整なしの 3 つの足がそろうか（判断 6）。"""
    return day in ctx.spy_days and day in ctx.bars.ratios


def _problem(ctx: _Context, day: date) -> _Steps | None:
    if ctx.bars.jump_day is not None and day >= ctx.bars.jump_day:
        return _Steps(jump=ctx.bars.jump_day)
    if not _available(ctx, day):
        return _Steps(held=day)
    return None


def _steps(ctx: _Context, last: repo.StoredEvaluation | None, *, limit: int | None) -> _Steps:
    """`last`（この回の最後の行）から、今判定する日を決める。limit は 1 回に保存する日数の上限。"""
    latest = ctx.latest
    if last is not None and last.trade_date >= latest:
        redo = last.trade_date == latest and _available(ctx, latest)
        return _Steps(days=(latest,), redo=True) if redo else _Steps()
    if last is None or ctx.instrument.segment is Segment.CORE:
        return _problem(ctx, latest) or _Steps(days=(latest,))
    days: list[date] = []
    for day in us_market_calendar.trading_days(last.trade_date, latest):
        if day in ctx.bars.bad_days:
            continue
        problem = _problem(ctx, day)
        if problem is not None:
            return replace(problem, days=tuple(days))
        if limit is not None and len(days) >= limit:
            return _Steps(days=tuple(days), more=True)
        days.append(day)
    return _Steps(days=tuple(days))


def _not_yet_bought(ctx: _Context) -> bool:
    return ctx.entry_date is not None and ctx.entry_date > ctx.latest


# ---- 1 日の判定 ----


def _micros(value: Fraction) -> int:
    return round(value * _MICROS)


def _ratio_of(text: str | None) -> Fraction | None:
    return None if text is None else Fraction(text)


def _entry_value(ctx: _Context, day: date) -> Fraction | None:
    """起点の値を `day` の株数の基準に直す（設計 5-1）。"""
    if ctx.value is None or ctx.value_day is None:
        return None
    return ctx.value * ctx.bars.ratios[day] / ctx.bars.ratios[ctx.value_day]


def _high(
    ctx: _Context, day: date, prev: repo.StoredEvaluation | None, floor: Fraction | None
) -> tuple[date, Fraction] | None:
    """買ってからの高値（`day` の株数の基準）と、その日。分からなければ None。"""
    if ctx.entry_date is None:
        return None
    bars = ctx.bars
    ratio = bars.ratios[day]
    if prev is None or prev.high_micros is None or prev.high_date is None:
        if floor is None:
            return None
        closes = [(d, bars.splits[d] * ratio) for d in bars.days[: bisect_right(bars.days, day)]]
        return high_since(closes, since=ctx.entry_date, floor=floor)
    base = nearest_on_or_before(prev.trade_date, bars.ratios)
    if base is None:
        return None
    best = (prev.high_date, Fraction(prev.high_micros, _MICROS) * ratio / bars.ratios[base])
    for d in bars.days[bisect_right(bars.days, prev.trade_date) : bisect_right(bars.days, day)]:
        close = bars.splits[d] * ratio
        if close > best[1]:
            best = (d, close)
    return best


def _vti_checks(ctx: _Context, entry: date, day: date) -> list[tuple[date, Fraction | None]]:
    """1 年ごとの日の「買ってからの上昇率 − VTI の上昇率」。足が無い回は None。"""
    vti = {} if ctx.compare is None else ctx.compare.splits
    both = ctx.bars.splits.keys() & vti.keys()
    start = nearest_on_or_before(entry, both)
    base = None
    if ctx.value is not None and ctx.value_day is not None:
        base = ctx.value / ctx.bars.ratios[ctx.value_day]
    checks: list[tuple[date, Fraction | None]] = []
    for anniversary in anniversaries(entry, day):
        end = nearest_on_or_before(anniversary, both)
        diff = None
        if base is not None and start is not None and end is not None:
            diff = (ctx.bars.splits[end] / base - 1) - (vti[end] / vti[start] - 1)
        checks.append((end or anniversary, diff))
    return checks


def _filed_on(accepted: datetime | None, day: date) -> date:
    return day if accepted is None else to_new_york(accepted).date()


def _thesis_mark(thesis: theses_repo.StoredThesis | None) -> str | None:
    return None if thesis is None else thesis.adopted_at.isoformat()


def _thesis_judged(
    ctx: _Context, kind: SignalKind, day: date, settings: Mapping[str, Any]
) -> _Judged:
    """仮説の 2 種別。型の値は、今の既定値ではなく仮説を採った時の値。"""
    thesis, row = ctx.thesis, ctx.materials
    if thesis is None:
        return _Judged(no_thesis(), day, settings)
    basis_key, accepted = "", None
    if row is None:
        evaluation = Evaluation(SignalState.UNKNOWN, _NO_MATERIALS)
    elif row.basis_period_end is None:
        evaluation = Evaluation(SignalState.UNKNOWN, _NO_BASIS)
    else:
        basis_key, accepted = row.basis_period_end.isoformat(), row.basis_accepted
        judge = thesis_broken if kind is SignalKind.THESIS_BROKEN else thesis_stalled
        evaluation = judge(
            thesis.baseline,
            numbers_of(row),
            reports=quarters_since(thesis.basis_period_end, row.basis_period_end),
            values=thesis.values,
        )
    mark = {THESIS_MARK: thesis.adopted_at.isoformat()}
    return _Judged(
        replace(evaluation, evidence={**evaluation.evidence, **mark}),
        _filed_on(accepted, day),
        settings,
        basis_key=basis_key,
        basis_accepted=accepted,
    )


def _company_judged(ctx: _Context, kind: SignalKind, day: date, settings: Mapping[str, Any]) -> _Judged:
    """会社の材料に依る種別（育ち方・減配・仮説）。"""
    if kind in _THESIS_KINDS:
        return _thesis_judged(ctx, kind, day, settings)
    row = ctx.materials
    if row is None:
        return _Judged(Evaluation(SignalState.UNKNOWN, _NO_MATERIALS), day, settings)
    basis_key = "" if row.basis_period_end is None else row.basis_period_end.isoformat()
    change = None
    if kind is SignalKind.DIVIDEND_CUT:
        evaluation = dividend_cut_signal(
            row.dividend_cut, row.dividend_cut_reason or "", dps=_ratio_of(row.dps_latest)
        )
        change = _ratio_of(row.dividend_change)
        # 決算期末が無いと、同じ減配かを見分けられない
        if evaluation.state is SignalState.FIRED and not basis_key:
            evaluation = Evaluation(SignalState.UNKNOWN, _NO_BASIS)
    else:
        evaluation = growth_worse(
            _ratio_of(row.asset_profit_gap),
            _ratio_of(row.share_change),
            share_pct=settings["multibagger_share_increase_pct"],
        )
    return _Judged(
        evaluation,
        _filed_on(row.basis_accepted, day),
        settings,
        basis_key=basis_key,
        basis_accepted=row.basis_accepted,
        change=change,
    )


def _judge_kind(
    ctx: _Context,
    kind: SignalKind,
    day: date,
    settings: Settings,
    *,
    close: Fraction,
    entry_value: Fraction | None,
    high: Fraction | None,
) -> _Judged:
    name = _SETTING_OF.get(kind)
    used: dict[str, Any] = {} if name is None else {name: getattr(settings, name)}
    if kind in _MATERIAL_KINDS:
        return _company_judged(ctx, kind, day, used)
    if kind is SignalKind.STOP:
        result = stop_line(close, entry_value, pct=settings.rotation_stop_pct)
        if entry_value is None:
            # 日も値も無ければ、足の問題ではなく入力の不足（画面で買った日の入力を促す）
            nothing = ctx.entry_date is None and ctx.value is None
            result = Evaluation(SignalState.UNKNOWN, _NO_ENTRY_DATE if nothing else _NO_ENTRY_BAR)
        return _Judged(result, day, used)
    entry = ctx.entry_date
    if entry is None:
        return _Judged(Evaluation(SignalState.UNKNOWN, _NO_ENTRY_DATE), day, used)
    if kind is SignalKind.TIMEOUT:
        held = bisect_right(ctx.held_days, day)
        return _Judged(timeout(held, limit=settings.rotation_timeout_days), day, used)
    if kind is SignalKind.VTI_LAG:
        if entry_value is None:
            return _Judged(Evaluation(SignalState.UNKNOWN, _NO_ENTRY_BAR), day, used)
        checks = _vti_checks(ctx, entry, day)
        result = vti_lag(checks, times=settings.multibagger_vti_lag_years)
        last = checks[-1][0] if checks else None
        # 同じ年の比べかは 1 年ごとの日で見分ける（比べた日は、足が後からそろうと変わる）
        years = anniversaries(entry, day)
        return _Judged(
            result,
            last or day,
            used,
            basis_key=years[-1].isoformat() if years else "",
        )
    if kind is SignalKind.TRAIL:
        result = trail_line(close, high, pct=settings.rotation_trail_pct)
    else:
        result = drawdown(close, high, pct=settings.multibagger_drawdown_pct)
    if high is None and entry_value is None:
        result = Evaluation(SignalState.UNKNOWN, _NO_ENTRY_BAR)
    level = None
    if kind is SignalKind.DRAWDOWN and high is not None and high > 0:
        level = close / high - 1
    return _Judged(result, day, used, level=level)


def _judge_day(
    ctx: _Context,
    day: date,
    prev: repo.StoredEvaluation | None,
    settings: Settings,
    *,
    settings_source: str,
    stamp: datetime,
) -> _Day:
    """1 日ぶんの行と、種別ごとの判定。`day` は 3 つの足がそろう日。財務などは最新の日だけ。"""
    close = ctx.bars.raw[day]
    entry_value = _entry_value(ctx, day)
    best = _high(ctx, day, prev, entry_value)
    high = None if best is None else best[1]
    judged = {
        kind: _judge_kind(
            ctx, kind, day, settings, close=close, entry_value=entry_value, high=high
        )
        for kind in kinds_for(ctx.instrument.segment, is_etf=ctx.is_etf)
        if (day == ctx.latest or kind in PRICE_KINDS)
        and (settings.thesis_signals_enabled or kind not in _THESIS_KINDS)
    }
    uses_materials = any(kind in _MATERIAL_KINDS for kind in judged)
    accepted = None
    if uses_materials and ctx.materials is not None:
        accepted = ctx.materials.basis_accepted
    row = repo.StoredEvaluation(
        instrument_id=ctx.instrument.id,
        position_no=ctx.instrument.position_no,
        run_no=ctx.instrument.run_no,
        trade_date=day,
        segment=ctx.instrument.segment.value,
        close_micros=_micros(close),
        entry_value_micros=None if entry_value is None else _micros(entry_value),
        high_micros=None if best is None else _micros(best[1]),
        high_date=None if best is None else best[0],
        signals={
            kind.value: {
                "state": item.evaluation.state.value,
                "missing": item.evaluation.missing,
                "evidence": dict(item.evaluation.evidence),
            }
            for kind, item in judged.items()
        },
        rules_version=RULES_VERSION,
        settings_source=settings_source,
        materials_accepted=accepted,
        backfilled=day != ctx.latest,
        created_at=stamp,
    )
    return _Day(row, judged, settings.rotation_timeout_days)


# ---- 合図の記録 ----


def _today(item: _Judged, *, high_date: date | None, since: date | None) -> Today:
    return Today(
        item.evaluation.state,
        level=item.level,
        # 前の合図の後に高値を更新したか（急落の続きを終わらせる条件）
        made_new_high=high_date is not None and since is not None and high_date > since,
        basis_key=item.basis_key,
        change=item.change,
        dps=_ratio_of(item.evaluation.evidence.get("dps")),
    )


def _last_state(event: repo.StoredEvent, day: date) -> LastEvent:
    days = None
    if event.decided_at is not None:
        decided = to_new_york(event.decided_at).date()
        days = len(us_market_calendar.trading_days(decided, day))
    return LastEvent(
        basis_key=event.basis_key,
        decision=event.decision,
        resolved=event.resolved_on is not None,
        days_since_decision=days,
        decision_level=event.decision_level,
        change=event.dividend_change,
        dps=_ratio_of(event.evidence.get("dps")),
    )


def _add(
    session: Session,
    ctx: _Context,
    kind: SignalKind,
    item: _Judged,
    *,
    day: date,
    stamp: datetime,
    resolved_on: date | None = None,
) -> None:
    """合図を 1 件足す。前の回で同じ出来事に判断があれば引き継ぐ（判断 14）。"""
    instrument = ctx.instrument
    carried = repo.carried_decision(
        session,
        instrument.id,
        position_no=instrument.position_no,
        run_no=instrument.run_no,
        kind=kind,
        occurred_on=item.occurred_on,
    )
    repo.add_event(
        session,
        repo.StoredEvent(
            instrument_id=instrument.id,
            position_no=instrument.position_no,
            run_no=instrument.run_no,
            kind=kind.value,
            occurred_on=item.occurred_on,
            found_on=ctx.latest,
            evaluated_on=day,
            rules_version=RULES_VERSION,
            settings=item.settings,
            basis_key=item.basis_key,
            basis_accepted=item.basis_accepted,
            dividend_change=item.change,
            evidence=dict(item.evaluation.evidence),
            created_at=stamp,
            resolved_on=resolved_on,
            decision=None if carried is None else carried.decision,
            decided_at=None if carried is None else carried.decided_at,
            decision_level=None if carried is None else carried.decision_level,
        ),
    )


def _advance(
    session: Session, ctx: _Context, kind: SignalKind, judged: _Day, stamp: datetime
) -> None:
    """その日の判定で、1 種別の合図の記録を進める。"""
    day = judged.row.trade_date
    item = judged.judged[kind]
    last = repo.last_event(session, ctx.instrument.id, ctx.instrument.run_no, kind)
    step = next_step(
        kind,
        None if last is None else _last_state(last, day),
        _today(
            item,
            high_date=judged.row.high_date,
            since=None if last is None else last.occurred_on,
        ),
        limit=judged.timeout_limit,
    )
    if step in (Step.RESOLVE, Step.RESOLVE_AND_NEW) and last is not None and last.id is not None:
        repo.resolve_event(session, last.id, day)
    if step in (Step.NEW, Step.RESOLVE_AND_NEW):
        # 出し直す合図は、今日出たものとして記録する（株価と財務の発生日は、判定が持つ値のまま）
        _add(session, ctx, kind, item, day=day, stamp=stamp)


def _first_judgement(
    ctx: _Context, settings: Settings, stamp: datetime
) -> tuple[_Day, dict[SignalKind, _Simulated]]:
    """起点の日の後から最新の日までを、今の設定値でメモリの中だけで順に判定する（判断 10）。"""
    days: tuple[date, ...] = (ctx.latest,)
    if ctx.entry_date is not None and ctx.entry_date < ctx.latest:
        days = us_market_calendar.trading_days(ctx.entry_date, ctx.latest)
    events: dict[SignalKind, _Simulated] = {}
    judged: _Day | None = None
    for day in days:
        if not _available(ctx, day):
            continue
        judged = _judge_day(
            ctx,
            day,
            None if judged is None else judged.row,
            settings,
            settings_source="as_of",
            stamp=stamp,
        )
        for kind, item in judged.judged.items():
            if kind not in PRICE_KINDS:
                continue
            last = events.get(kind)
            step = next_step(
                kind,
                None
                if last is None
                else LastEvent("", None, last.resolved_on is not None, None, None, None),
                _today(
                    item,
                    high_date=judged.row.high_date,
                    since=None if last is None else last.judged.occurred_on,
                ),
                limit=judged.timeout_limit,
            )
            if step is Step.RESOLVE and last is not None:
                events[kind] = replace(last, resolved_on=day)
            elif step is Step.NEW:
                events[kind] = _Simulated(item)
    if judged is None or judged.row.trade_date != ctx.latest:
        raise ValueError("最新の日の足が無いのに判定しようとした")
    return judged, events


def _record_first(
    session: Session,
    ctx: _Context,
    judged: _Day,
    events: Mapping[SignalKind, _Simulated],
    stamp: datetime,
) -> None:
    """初めての判定の合図を記録する。判定し直しで残った判断のある合図とは重ねない。"""
    for kind in judged.judged:
        if kind not in PRICE_KINDS:
            _advance(session, ctx, kind, judged, stamp)
            continue
        wanted = events.get(kind)
        # 終わった合図を残すのは、売りの合図だけ
        if wanted is not None and wanted.resolved_on is not None and kind not in SELL_KINDS:
            wanted = None
        last = repo.last_event(session, ctx.instrument.id, ctx.instrument.run_no, kind)
        if last is not None and last.resolved_on is None:
            if (
                wanted is not None
                and wanted.resolved_on is not None
                and wanted.judged.occurred_on == last.occurred_on
                and last.id is not None
            ):
                repo.resolve_event(session, last.id, wanted.resolved_on)
            else:
                _advance(session, ctx, kind, judged, stamp)
        elif wanted is not None:
            if (
                last is None
                or last.resolved_on is None
                or wanted.judged.occurred_on > last.resolved_on
            ):
                _add(
                    session,
                    ctx,
                    kind,
                    wanted.judged,
                    day=ctx.latest,
                    stamp=stamp,
                    resolved_on=wanted.resolved_on,
                )
            elif wanted.resolved_on is None:
                # 終わった合図より前から続いている（幅を狭めたなど）。昔の発生日で足すと、この合図が
                # いちばん新しい合図にならず次の日にまた出るので、最新の日に出し直した合図にする
                _advance(session, ctx, kind, judged, stamp)


def _close_superseded(session: Session, ctx: _Context, day: date) -> None:
    """開き直した合図より新しい合図があれば、古いほうは終わりに戻す（1 種別で続くのは 1 件）。"""
    for event in repo.events_for(session, ctx.instrument.id):
        if event.run_no != ctx.instrument.run_no or event.resolved_on is not None:
            continue
        last = repo.last_event(session, ctx.instrument.id, event.run_no, SignalKind(event.kind))
        if last is not None and last.id != event.id and event.id is not None:
            repo.resolve_event(session, event.id, day)


def _close_thesis_events(session: Session, ctx: _Context, *, enabled: bool) -> None:
    """設定で止めたときと仮説を作り直したときの、続いている仮説の合図を終わらせる。

    判定し直しは最新の日に終わらせた合図を開き直すので、その後にも呼ぶ。
    """
    mark = _thesis_mark(ctx.thesis)
    for event in repo.events_for(session, ctx.instrument.id):
        if (
            event.run_no != ctx.instrument.run_no
            or event.resolved_on is not None
            or event.kind not in _THESIS_KINDS
        ):
            continue
        if enabled and (mark is None or event.evidence.get(THESIS_MARK) == mark):
            continue
        assert event.id is not None  # DB から読んだ行
        repo.resolve_event(session, event.id, ctx.latest)


# ---- 保存 ----


def _content(row: repo.StoredEvaluation) -> repo.StoredEvaluation:
    return replace(row, id=None, created_at=datetime.min)


def _materials_are_older(ctx: _Context, stored: repo.StoredEvaluation) -> bool:
    """手元の会社の材料が、保存済みの行を作ったときより古い（判断 28）。"""
    if stored.materials_accepted is None:
        return False
    accepted = None if ctx.materials is None else ctx.materials.basis_accepted
    return accepted is None or accepted < stored.materials_accepted


def _last_with_materials(
    session: Session, instrument_id: int, run_no: int, day: date
) -> repo.StoredEvaluation | None:
    """この回の `day` より前で、会社の材料を使って判定したいちばん新しい行。"""
    found = session.scalar(
        select(func.max(DailyEvaluation.trade_date)).where(
            DailyEvaluation.instrument_id == instrument_id,
            DailyEvaluation.run_no == run_no,
            DailyEvaluation.trade_date < day,
            DailyEvaluation.materials_accepted.is_not(None),
        )
    )
    return None if found is None else repo.evaluation_on_or_before(session, instrument_id, run_no, found)


def _keep_company_signals(session: Session, ctx: _Context, judged: _Day) -> _Day:
    """手元の会社の材料が、前に使ったものより古い端末では、材料に依る種別を判定し直さない（判断 28）。

    行にはその行の状態と受付を写し、合図の記録は進めない。手元に材料や受付が無いときは、そのまま。
    仮説の 2 種別は、前の行が今の仮説で判定したものだけ写す（作り直した仮説の状態を戻さない）。
    """
    kinds = [kind for kind in judged.judged if kind in _MATERIAL_KINDS]
    if not kinds or ctx.materials is None or ctx.materials.basis_accepted is None:
        return judged
    row = judged.row
    kept = _last_with_materials(session, row.instrument_id, row.run_no, row.trade_date)
    if kept is None or not _materials_are_older(ctx, kept):
        return judged
    mark = _thesis_mark(ctx.thesis)
    kinds = [
        kind
        for kind in kinds
        # 前の行に無い・形が壊れている種別は写せないので、手元の材料で判定したままにする
        if isinstance(found := kept.signals.get(kind.value), dict)
        and (kind not in _THESIS_KINDS or found.get("evidence", {}).get(THESIS_MARK) == mark)
    ]
    return replace(
        judged,
        row=replace(
            row,
            signals={**row.signals, **{kind.value: kept.signals[kind.value] for kind in kinds}},
            materials_accepted=kept.materials_accepted,
        ),
        judged={kind: item for kind, item in judged.judged.items() if kind not in kinds},
    )


def _judge_and_record(
    session: Session,
    ctx: _Context,
    day: date,
    *,
    current: Settings,
    changes: tuple[StoredRuleChange, ...],
    stored: repo.StoredEvaluation | None,
    stamp: datetime,
) -> bool:
    """`day` の行と合図の記録を保存する。`stored` は判定し直す行。書かなければ False。"""
    iid, run_no = ctx.instrument.id, ctx.instrument.run_no
    prev = repo.evaluation_on_or_before(session, iid, run_no, day - timedelta(days=1))
    settings, source = current, "as_of"
    if day != ctx.latest:
        settings, restored = settings_as_of(current, changes, at=close_of(day))
        source = "as_of" if restored else "current"
    events: dict[SignalKind, _Simulated] | None = None
    if prev is None:
        judged, events = _first_judgement(ctx, current, stamp)
    else:
        judged = _judge_day(ctx, day, prev, settings, settings_source=source, stamp=stamp)
        judged = _keep_company_signals(session, ctx, judged)
    if stored is not None:
        if _content(judged.row) == _content(stored) or _materials_are_older(ctx, stored):
            return False
        repo.delete_undecided_events_on(session, iid, run_no, day)
        repo.reopen_events_resolved_on(session, iid, run_no, day)
        _close_thesis_events(session, ctx, enabled=current.thesis_signals_enabled)
    repo.save_evaluation(session, judged.row)
    session.flush()
    if events is None:
        for kind in judged.judged:
            _advance(session, ctx, kind, judged, stamp)
    else:
        _record_first(session, ctx, judged, events, stamp)
    if stored is not None:
        _close_superseded(session, ctx, day)
    return True


# ---- 入口 ----


def _needed(held: Mapping[str, date], latest: date, stamp: datetime) -> int:
    through = max(us_market_calendar.expected_bar_date(stamp), latest)
    return needed_bars(min(held.values()) if held else None, through)


def backfill_signals(session: Session, *, now: datetime | None = None) -> BackfillSummary:
    """保有の全部の銘柄を、最後の判定の後から最新の取引日まで判定して保存し、commit する。

    完了した価格 run が無ければ、何もしない。
    """
    stamp = _naive_utc(now)
    run = load_run(session)
    if run is None:
        return BackfillSummary(0, 0, None, {}, {}, {}, needed_bars(None, stamp.date()), False)
    current = load_settings(session)
    changes = list_rule_changes(session)
    cache: dict[int, SeriesBars] = {}
    saved = replaced = 0
    more = False
    held: dict[str, date] = {}
    jumps: dict[str, date] = {}
    skipped: Counter[str] = Counter()

    for instrument in _holdings(session):
        ctx = _context(session, run, instrument, cache)
        if ctx is None:
            skipped[REASON_NOT_COVERED] += 1
            continue
        if _not_yet_bought(ctx):
            continue
        ctx = _fill_reference_price(session, ctx, stamp)
        last = repo.latest_evaluation(session, instrument.id, instrument.run_no)
        steps = _steps(ctx, last, limit=MAX_DAYS_PER_INSTRUMENT)
        for day in steps.days:
            wrote = _judge_and_record(
                session,
                ctx,
                day,
                current=current,
                changes=changes,
                stored=last if steps.redo else None,
                stamp=stamp,
            )
            if wrote and steps.redo:
                replaced += 1
            elif wrote:
                saved += 1
        if not current.thesis_signals_enabled:
            _close_thesis_events(session, ctx, enabled=False)
        if steps.held is not None:
            held[instrument.ticker] = steps.held
        if steps.jump is not None:
            jumps[instrument.ticker] = steps.jump
        more = more or steps.more

    session.commit()
    return BackfillSummary(
        saved=saved,
        replaced=replaced,
        latest_trading_day=run.latest,
        held=held,
        jumps=jumps,
        skipped=dict(skipped),
        needed_bars=_needed(held, run.latest, stamp),
        more=more,
    )


def pending_backfill(session: Session, *, now: datetime | None = None) -> PendingBackfill:
    """何も保存せずに、今さかのぼりを動かしたら足の欠けで止まる銘柄を返す。"""
    stamp = _naive_utc(now)
    run = load_run(session)
    if run is None:
        return PendingBackfill(None, {}, needed_bars(None, stamp.date()))
    cache: dict[int, SeriesBars] = {}
    held: dict[str, date] = {}
    for instrument in _holdings(session):
        ctx = _context(session, run, instrument, cache)
        if ctx is None or _not_yet_bought(ctx):
            continue
        last = repo.latest_evaluation(session, instrument.id, instrument.run_no)
        steps = _steps(ctx, last, limit=None)
        if steps.held is not None:
            held[instrument.ticker] = steps.held
    return PendingBackfill(run.latest, held, _needed(held, run.latest, stamp))


def current_hold(
    session: Session, instrument: StoredInstrument, *, now: datetime | None = None
) -> Hold | None:
    """画面用（読むだけ）: 取れている株価の最新の取引日まで判定が進んでいない理由。

    進んでいるとき・理由が無いとき（次の判定で進む）は None。足が確定しているはずの日まで
    株価を取れているかは、呼ぶ側が行の取引日で確かめる（判断 19）。`now` は呼ぶ側の形をそろえるための引数。
    """
    if instrument.status is not InstrumentStatus.HOLDING:
        return None
    run = load_run(session)
    if run is None:
        return Hold(HoldKind.NO_PRICES, None)
    ctx = _context(session, run, instrument, {})
    if ctx is None:
        # 銘柄の一覧にあれば、登録した後の取得がまだ終わっていないだけ（取り終えた run は登録の前のもの）
        listed = session.scalar(select(Security.id).where(Security.symbol == instrument.ticker))
        return Hold(HoldKind.NOT_COVERED if listed is None else HoldKind.NO_PRICES, None)
    if _not_yet_bought(ctx):
        return Hold(HoldKind.BEFORE_ENTRY, ctx.entry_date)
    last = repo.latest_evaluation(session, instrument.id, instrument.run_no)
    steps = _steps(ctx, last, limit=None)
    if steps.jump is not None:
        return Hold(HoldKind.JUMP, steps.jump)
    if steps.held is not None:
        return Hold(HoldKind.MISSING_BAR, steps.held)
    return None
