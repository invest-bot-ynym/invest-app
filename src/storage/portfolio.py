"""instruments ＋ app_settings ＋ 合図の判定から画面1枚分の PortfolioSnapshot を組み立てる。

読むだけ（GET の画面が使うので、何も書かない）。
株価そのもの（配当・分析）はまだ埋めず、dataclass の既定値（None）のままにする。
"""

from datetime import UTC, date, datetime
from decimal import Decimal
from fractions import Fraction

from sqlalchemy.orm import Session

from src.analysis.signals import THESIS_MARK, SignalKind, kinds_for
from src.domain.clock import JST, today_jst
from src.domain.entry import MICROS_PER_DOLLAR
from src.domain.labels import SEGMENT_LABEL
from src.domain.signal_board import (
    THESIS_KINDS,
    HoldingSignals,
    OpenEvent,
    ShownSignal,
    ShownState,
    WaitReason,
)
from src.domain.types import (
    Candidate,
    Holding,
    InstrumentStatus,
    PortfolioSnapshot,
    SecurityKind,
    Settings,
    ThesisNotes,
)
from src.market.holding_industries import held_groups
from src.market.signal_inputs import PriceRun, load_run
from src.market.signal_run import HoldKind, current_hold
from src.market.us_market_calendar import expected_bar_date
from src.storage import positions_repo, signals_repo, theses_repo
from src.storage.instruments_repo import StoredInstrument, list_instruments
from src.storage.models import Security
from src.storage.settings_repo import load_settings
from src.storage.signals_repo import StoredEvaluation

# 行に無い種別の「足りない入力」の名前
_NO_RESULT = "判定の結果"
# 仮説を採った直後の、判定の根拠（`signals.thesis_broken`・`thesis_stalled` が決算 0 個で返すものと同じ）
_ADOPTED_EVIDENCE = {
    SignalKind.THESIS_BROKEN: {"waiting": "next"},
    SignalKind.THESIS_STALLED: {"waiting": "fourth", "reports": "0"},
}


def _thesis_notes(stored: StoredInstrument) -> ThesisNotes | None:
    """4欄すべて None なら None（domain は storage に依存しないので、
    StoredInstrument からの変換はここで行う）。"""
    notes = ThesisNotes(
        thesis=stored.thesis,
        hold_conditions=stored.hold_conditions,
        review_conditions=stored.review_conditions,
        exit_reasons=stored.exit_reasons,
    )
    return None if notes.is_empty else notes


def _dollars(micros: int | Fraction | None) -> Decimal | None:
    if micros is None:
        return None
    value = Fraction(micros)
    return Decimal(value.numerator) / Decimal(value.denominator) / MICROS_PER_DOLLAR


def to_holding(stored: StoredInstrument, signals: HoldingSignals | None = None) -> Holding:
    return Holding(
        ticker=stored.ticker,
        name=stored.name,
        segment=stored.segment,
        kind=stored.kind,
        category_label=SEGMENT_LABEL[stored.segment],
        entry_date=stored.entry_date,
        entry_price=_dollars(stored.entry_price_micros),
        entry_price_source=stored.entry_price_source,
        signals=signals,
        thesis_notes=_thesis_notes(stored),
        instrument_id=stored.id,
    )


def _to_candidate(stored: StoredInstrument) -> Candidate:
    # 「（想定）」は付けない（view/holdings.py が表示時に付ける。二重になる）
    return Candidate(
        ticker=stored.ticker,
        name=stored.name,
        kind=stored.kind,
        planned_segment=stored.segment,
        category_label=SEGMENT_LABEL[stored.segment],
        thesis_notes=_thesis_notes(stored),
    )


def _is_etf(session: Session, stored: StoredInstrument, run: PriceRun | None) -> bool:
    """判定（`signal_run`）と同じ見分け方。違うと、判定していない種別を「結果が無い」と出す。"""
    if stored.kind is SecurityKind.ETF:
        return True
    security_id = None if run is None else run.security_ids.get(stored.ticker)
    security = None if security_id is None else session.get(Security, security_id)
    return security is not None and security.is_etf


def _judged(raw: object) -> ShownSignal:
    """判定の行の 1 種別ぶん。"""
    if not isinstance(raw, dict):
        return ShownSignal(ShownState.UNKNOWN, WaitReason.INPUT, missing=_NO_RESULT)
    state = ShownState(raw["state"])
    reason = WaitReason.INPUT if state is ShownState.UNKNOWN else None
    evidence = raw.get("evidence", {})
    # 決算を待っている仮説の合図は、行では UNKNOWN。画面では「判定待ち」にする
    if "waiting" in evidence:
        state, reason = ShownState.PENDING, WaitReason.NEXT_REPORT
    return ShownSignal(state, reason, missing=raw.get("missing", ""), evidence=evidence)


def _just_adopted(
    session: Session, stored: StoredInstrument, row: StoredEvaluation
) -> dict[SignalKind, ShownSignal]:
    """最新の行が今の仮説で判定したものでないときの、仮説の 2 種別の状態（決算を待っている）。

    採った後に判定がまだ動いていない（株価を取れていない・会社の材料が古い端末）と、行には前の仮説の結果か
    「未設定」が残っている。採った時の決算が基準なので、次の決算までは必ず待ちになる。
    """
    thesis = theses_repo.current_thesis(session, stored.id, stored.position_no)
    if thesis is None:
        return {}
    shown = {}
    for kind, evidence in _ADOPTED_EVIDENCE.items():
        judged = row.signals.get(kind.value)
        mark = judged.get("evidence", {}).get(THESIS_MARK) if isinstance(judged, dict) else None
        if mark != thesis.adopted_at.isoformat():
            shown[kind] = ShownSignal(
                ShownState.PENDING, WaitReason.NEXT_REPORT, evidence=evidence
            )
    return shown


def _waiting(
    session: Session,
    stored: StoredInstrument,
    *,
    run: PriceRun | None,
    judged_through: date | None,
    expected_day: date,
    now: datetime,
) -> ShownSignal:
    """判定の行が最新の取引日まで来ていない理由（判断 19）。"""
    fetching = ShownSignal(ShownState.PENDING, WaitReason.FETCHING)
    if run is not None and judged_through is not None and stored.ticker in run.security_ids:
        # 取れた足の最後まで判定が済んでいる（株価を取る前に開いた、いちばん多い形）。足は重いので読み直さない
        if judged_through >= run.latest:
            return fetching
    hold = current_hold(session, stored, now=now)
    # None は、取れた足までは判定が進んでいて、足が最新の取引日に届いていない
    if hold is None or hold.kind is HoldKind.NO_PRICES:
        return fetching
    match hold.kind:
        case HoldKind.BEFORE_ENTRY:
            return ShownSignal(ShownState.PENDING, WaitReason.BEFORE_ENTRY)
        case HoldKind.MISSING_BAR:
            # 取得がまだ最新の取引日まで済んでいなければ、欠けではなく取得の途中
            if run is None or run.latest < expected_day:
                return fetching
            return ShownSignal(ShownState.UNKNOWN, WaitReason.MISSING_BAR, day=hold.day)
        case HoldKind.JUMP:
            return ShownSignal(ShownState.UNKNOWN, WaitReason.JUMP, day=hold.day)
    return ShownSignal(ShownState.UNKNOWN, WaitReason.NOT_COVERED)


def _open_events(session: Session, stored: StoredInstrument) -> tuple[OpenEvent, ...]:
    """今の回の合図の記録。新しい順。"""
    events: list[OpenEvent] = []
    for event in signals_repo.events_for(session, stored.id):
        if event.run_no != stored.run_no or event.id is None:
            continue
        decided = event.decided_at
        events.append(
            OpenEvent(
                event_id=event.id,
                kind=SignalKind(event.kind),
                occurred_on=event.occurred_on,
                found_on=event.found_on,
                stage=event.stage,
                resolved_on=event.resolved_on,
                decision=event.decision,
                # DB は naive UTC
                decided_on=None
                if decided is None
                else decided.replace(tzinfo=UTC).astimezone(JST).date(),
                settings=event.settings,
                evidence=event.evidence,
            )
        )
    return tuple(events)


def _holding_signals(
    session: Session,
    stored: StoredInstrument,
    *,
    run: PriceRun | None,
    expected_day: date,
    now: datetime,
    settings: Settings,
) -> HoldingSignals:
    kinds = kinds_for(stored.segment, is_etf=_is_etf(session, stored, run))
    row = signals_repo.latest_evaluation(session, stored.id, stored.run_no)
    if row is not None and row.trade_date >= expected_day:
        states = {kind: _judged(row.signals.get(kind.value)) for kind in kinds}
    elif kinds:
        waiting = _waiting(
            session,
            stored,
            run=run,
            judged_through=None if row is None else row.trade_date,
            expected_day=expected_day,
            now=now,
        )
        states = dict.fromkeys(kinds, waiting)
    else:
        states = {}
    if not settings.thesis_signals_enabled:
        # 行の中身や株価待ちに関係なく、止めていると出す
        off = ShownSignal(ShownState.OFF)
        states = {kind: off if kind in THESIS_KINDS else shown for kind, shown in states.items()}
    elif row is not None and THESIS_KINDS & states.keys():
        states |= _just_adopted(session, stored, row)
    # 行が古くても、値はいちばん新しい行のものを出す（画面に基準の日を添える）
    entry_value = None if row is None else positions_repo.entry_value_on(session, stored, row)
    return HoldingSignals(
        trade_date=None if row is None else row.trade_date,
        close=None if row is None else _dollars(row.close_micros),
        entry_value=_dollars(entry_value),
        high=None if row is None else _dollars(row.high_micros),
        states=states,
        open_events=_open_events(session, stored),
        rebased=stored.segment_entry_date is not None,
        high_date=None if row is None else row.high_date,
    )


def build_portfolio_snapshot(session: Session, *, now: datetime | None = None) -> PortfolioSnapshot:
    stamp = now or datetime.now(UTC)
    expected_day = expected_bar_date(stamp)
    instruments = list_instruments(session)
    run = load_run(session) if instruments else None
    settings = load_settings(session)
    holdings: list[Holding] = []
    candidates: list[Candidate] = []
    for stored in instruments:
        if stored.status is InstrumentStatus.HOLDING:
            signals = _holding_signals(
                session, stored, run=run, expected_day=expected_day, now=stamp, settings=settings
            )
            holdings.append(to_holding(stored, signals))
        else:
            candidates.append(_to_candidate(stored))
    return PortfolioSnapshot(
        holdings=tuple(holdings),
        candidates=tuple(candidates),
        settings=settings,
        is_sample=False,
        today=today_jst(),
        expected_day=expected_day,
        same_industry=held_groups(session, instruments),
    )
