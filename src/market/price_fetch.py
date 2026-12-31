"""株価取得の組み立てと保持（Phase 3c-1 Task 5。

設計 `docs/plans/2026-09-23-3c1-price-fetch.md` D1〜D8。DB を読んで選抜し
（`load_targets` → `select_price_targets`）、Twelve Data から取得して保存する。
**1系列の取得ごとに commit する**（`PriceApiCall` が再開点）。途中で止まっても
同じ `as_of_date` の `running` run から再開できる。
"""

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from fractions import Fraction
from typing import Any, cast

from sqlalchemy import delete, func, select
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from src.analysis.market_figures import SECTOR_SYMBOLS
from src.market.credit_limiter import CreditLimiter
from src.market.price_selection import (
    BENCHMARK_MODES,
    BENCHMARK_SYMBOL,
    CORE_CAP,
    PriceCandidate,
    SelectionItem,
    select_price_targets,
)
from src.market.twelve_data import (
    DEFAULT_OUTPUTSIZE,
    PriceBarValue,
    TwelveDataAuthError,
    TwelveDataClient,
    TwelveDataError,
)
from src.market.us_market_time import is_bar_final
from src.storage.models import (
    CompanyMaterials,
    Instrument,
    PriceApiCall,
    PriceBar,
    PriceFetchRun,
    PriceSelection,
    Security,
)

DAILY_CREDIT_LIMIT = 800
# 新規 run を作るときの事前予算に残す予備（再試行など）。ynym 要望「未更新は避けたい」
CREDIT_RESERVE = 20
_DAILY_CAP_REASON = "1日のクレジット上限"
_BUDGET_TRIM_REASON = "当日のクレジット残が足りない"
_NO_FINAL_BAR_REASON = "確定した日足が無い"
# 1 銘柄の中で取る順（どの種類を取るかは `SelectionItem.modes`。run の `targets_json` に残す）
_MODE_ORDER = ("splits", "none", "all")
# `price_fetch_runs.screening_run_id` は空にできない列。総合点の run に結びつけるのをやめたので 0 を書く
# （列を変えると株価 DB の版が上がり、端末が全部の系列を取り直す）
NO_SCREENING_RUN = 0
# 値段の高さ（設計 30・31 章）のために長く取る本数。見る 756 取引日と、その始めの日に効いていた決算の提出日までの
# 約 330 日。何本でも 1 回の取得は 1 クレジット。毎日の処理は調整なしの足も取る銘柄（core と育成）、端末は
# `valued_holdings` の `splits` と `none` に使う。run の `outputsize`（判定に使う本数）はこの値にしない
# （判定の側が、新しい `outputsize` 本に切って読む）
VALUATION_OUTPUTSIZE = 1100
VALUATION_MODES = frozenset({"splits", "none"})
# 端末の取得（`browser_targets`）の枠の並びと、SPY のほかの比べる相手
_BROWSER_SEGMENT_ORDER = ("rotation", "multibagger", "core")
_VTI_SYMBOL = "VTI"


def targets_json(items: tuple[SelectionItem, ...]) -> str:
    """この run で取る系列 `[[symbol, adjustment_mode], ...]`（名前の順）の JSON。

    取るのは選抜が `selected` の銘柄の `item.modes`。`_fetch_selected` もこの JSON から取る系列を決める。
    run を作ったときの対象を残し、後で今の対象と同じかを確かめる（P3 判断 12）。
    """
    pairs = sorted(
        (item.symbol, mode) for item in items if item.status == "selected" for mode in item.modes
    )
    return json.dumps([list(pair) for pair in pairs], ensure_ascii=False, separators=(",", ":"))


def create_price_run(
    session: Session,
    *,
    as_of_date: date,
    items: tuple[SelectionItem, ...],
    started_at: datetime,
    outputsize: int = DEFAULT_OUTPUTSIZE,
) -> PriceFetchRun:
    """新しい `running` の run と、その選抜の行（`items` のとおり）を作って commit する。

    PC（`run_price_fetch`）とブラウザ（`src/browser/price_entry.py`）が同じ形の run を作る。
    """
    run = PriceFetchRun(
        as_of_date=as_of_date,
        screening_run_id=NO_SCREENING_RUN,
        status="running",
        started_at=started_at,
        finished_at=None,
        targets_json=targets_json(items),
        outputsize=outputsize,
    )
    session.add(run)
    session.flush()  # run.id を選抜行へ使うため
    session.add_all(
        PriceSelection(
            price_run_id=run.id,
            security_id=item.security_id,
            symbol=item.symbol,
            basis=item.basis,
            rank=item.rank,
            radar_score=None,  # 使わなくなった列（`NO_SCREENING_RUN` と同じ理由で残す）
            status=item.status,
            reason=item.reason,
        )
        for item in items
    )
    session.commit()
    return run


def price_bar_rows(
    run_id: int, security_id: int, mode: str, bars: tuple[PriceBarValue, ...]
) -> list[PriceBar]:
    """1 系列の日足（確定した足だけ渡す）を、保存する行にする。"""
    return [
        PriceBar(
            price_run_id=run_id,
            security_id=security_id,
            adjustment_mode=mode,
            bar_date=bar.bar_date,
            open_micros=bar.open_micros,
            high_micros=bar.high_micros,
            low_micros=bar.low_micros,
            close_micros=bar.close_micros,
            volume=bar.volume,
        )
        for bar in bars
    ]


class InsufficientCreditsError(Exception):
    """SPY と業種の ETF だけで当日のクレジット残（予備を除く）を超える。新規 run は作らない。"""


@dataclass(frozen=True)
class PriceFetchSummary:
    price_run_id: int
    resumed: bool
    fetched_series: int
    failed: int
    not_updated: int
    excluded_by_cap: int


def _benchmark_id(session: Session) -> int:
    spy_id = session.execute(
        select(Security.id).where(Security.symbol == BENCHMARK_SYMBOL)
    ).scalar_one_or_none()
    if spy_id is None:
        raise ValueError(f"{BENCHMARK_SYMBOL} が securities にありません")
    return spy_id


def sector_targets(session: Session) -> tuple[tuple[str, int], ...]:
    """業種の ETF（ticker, security_id）。securities に無い ticker は入れない。"""
    ids: dict[str, int] = {
        symbol: security_id
        for symbol, security_id in session.execute(
            select(Security.symbol, Security.id).where(Security.symbol.in_(SECTOR_SYMBOLS))
        )
    }
    return tuple((symbol, ids[symbol]) for symbol in SECTOR_SYMBOLS if symbol in ids)


def browser_targets(session: Session) -> tuple[SelectionItem, ...]:
    """ブラウザが取る対象（全部の枠の保有と、比べる相手の SPY・VTI。候補は入れない）。

    保有は `splits` と `none`（調整なし）、SPY と VTI は `splits` だけ。core があれば、その銘柄と VTI は
    `all`（配当込み。成績にだけ使う）も取る。並びは rotation → multibagger → core の保有（同じ枠は ticker の順）→ SPY → VTI。
    SPY・VTI を持っていれば保有の行だけにする。SPY が securities に無いと ValueError（VTI が無いのは、行を作らないだけ）。
    """
    spy_id = _benchmark_id(session)
    holdings = session.execute(
        select(Instrument.segment, Instrument.ticker).where(Instrument.status == "holding")
    ).all()
    tickers = [
        row.ticker
        for row in sorted(holdings, key=lambda r: (_BROWSER_SEGMENT_ORDER.index(r.segment), r.ticker))
    ]
    ids: dict[str, int] = {
        row.symbol: row.id
        for row in session.execute(
            select(Security.symbol, Security.id).where(Security.symbol.in_([*tickers, _VTI_SYMBOL]))
        ).all()
    }

    core = {row.ticker for row in holdings if row.segment == "core"}
    with_total = core | ({_VTI_SYMBOL} if core else set())

    def modes(symbol: str, *base: str) -> tuple[str, ...]:
        return (*base, "all") if symbol in with_total else base

    items = [
        SelectionItem(
            symbol=ticker,
            security_id=ids.get(ticker),
            basis="holding",
            rank=rank,
            status="selected" if ticker in ids else "fetch_failed",
            reason="" if ticker in ids else "securities に無い",
            modes=modes(ticker, "splits", "none"),
        )
        for rank, ticker in enumerate(tickers, start=1)
    ]
    for symbol, security_id in ((BENCHMARK_SYMBOL, spy_id), (_VTI_SYMBOL, ids.get(_VTI_SYMBOL))):
        if security_id is None or symbol in tickers:
            continue
        items.append(
            SelectionItem(
                symbol=symbol,
                security_id=security_id,
                basis="benchmark",
                rank=len(items) + 1,
                status="selected",
                reason="",
                modes=modes(symbol, "splits"),
            )
        )
    return tuple(items)


def valued_holdings(session: Session) -> frozenset[str]:
    """値段の高さを端末で出す銘柄（core で持っている個別株）。登録か公開データのどちらかが ETF なら入れない。"""
    rows = session.execute(
        select(Instrument.ticker, Instrument.kind).where(
            Instrument.status == "holding", Instrument.segment == "core"
        )
    ).all()
    stocks = {row.ticker for row in rows if row.kind != "etf"}
    etfs = session.scalars(
        select(Security.symbol).where(Security.symbol.in_(stocks), Security.is_etf.is_(True))
    ).all()
    return frozenset(stocks.difference(etfs))


def load_targets(
    session: Session, *, as_of: datetime
) -> tuple[tuple[PriceCandidate, ...], tuple[PriceCandidate, ...], int]:
    """(乗換の候補, 育成の候補, SPY の security_id)。毎日の処理（Actions）の取得の対象の元。

    会社の材料が 1 行も無い・SPY が securities に無いと ValueError。
    """
    if session.scalar(select(CompanyMaterials.cik).limit(1)) is None:
        raise ValueError("会社の材料（company_materials）がありません（先に materials を実行してください）")
    # 端末もこのファイルを読むので、財務の一式を組む側は使うときにだけ読む
    from src.market.candidate_companies import (
        multibagger_companies,
        multibagger_order,
        rotation_companies,
        rotation_order,
    )

    rotation = rotation_order(rotation_companies(session))
    multibagger = multibagger_order(multibagger_companies(session, as_of=as_of))
    return rotation, multibagger, _benchmark_id(session)


def core_targets(session: Session) -> tuple[PriceCandidate, ...]:
    """値段の高さ（設計 30 章）を出すために取る core の会社（候補の並びの上から `CORE_CAP` 社）。"""
    from src.market.candidate_companies import core_companies

    return tuple(
        PriceCandidate(c.symbol, c.security_id, Fraction(c.figures.dividend_streak_years or 0))
        for c in core_companies(session)[:CORE_CAP]
    )


def credits_used_on(session: Session, day_utc: date) -> int:
    """その日（UTC）に `price_api_calls` が消費したクレジットの合計。"""
    start = datetime.combine(day_utc, datetime.min.time())
    end = start + timedelta(days=1)
    total = session.execute(
        select(func.coalesce(func.sum(PriceApiCall.credits), 0)).where(
            PriceApiCall.called_at >= start, PriceApiCall.called_at < end
        )
    ).scalar_one()
    return int(total)


def _apply_candidate_cap(
    items: tuple[SelectionItem, ...], max_candidates: int | None
) -> tuple[SelectionItem, ...]:
    """`max_candidates` があれば、候補の `selected` を上位から打ち切る。

    溢れた分は `excluded_by_cap` にする（SPY は対象外）。
    """
    if max_candidates is None:
        return items
    selected_count = 0
    result: list[SelectionItem] = []
    for item in items:
        if item.basis == "candidate" and item.status == "selected":
            if selected_count < max_candidates:
                selected_count += 1
            else:
                item = replace(item, status="excluded_by_cap")
        result.append(item)
    return tuple(result)


def _trim_to_budget(
    items: tuple[SelectionItem, ...], *, budget: int
) -> tuple[SelectionItem, ...]:
    """`budget`（credits）に収まるよう、候補の `selected` を、取る順の後ろから間引く。

    候補をすべて間引いても収まらない（＝SPY と業種の ETF だけで budget を超える）ときは
    `InsufficientCreditsError`（run を作らない安全装置。ynym 要望「未更新は避けたい」）。
    """
    items_list = list(items)
    needed = sum(len(item.modes) for item in items_list if item.status == "selected")
    if needed <= budget:
        return tuple(items_list)

    # rank の大きい方（= 乗換の、売上の伸びの低い方）から間引く
    candidate_indexes = sorted(
        (
            i
            for i, item in enumerate(items_list)
            if item.basis == "candidate" and item.status == "selected"
        ),
        key=lambda i: items_list[i].rank,
        reverse=True,
    )
    for i in candidate_indexes:
        if needed <= budget:
            break
        item = items_list[i]
        needed -= len(item.modes)
        items_list[i] = replace(item, status="excluded_by_cap", reason=_BUDGET_TRIM_REASON)

    if needed > budget:
        raise InsufficientCreditsError(
            f"当日のクレジット残が足りません（必要 {needed}・残り {budget}）"
        )

    return tuple(items_list)


def add_followups(
    session: Session,
    items: tuple[SelectionItem, ...],
    due: Sequence[tuple[str, int]],
    *,
    budget: int,
) -> tuple[SelectionItem, ...]:
    """答え合わせの結果を出すためだけに取る銘柄（銘柄, CIK）を、最後に足す（設計 5 章。`EXTRA_SERIES` まで）。

    候補を間引いた後の、残りの枠の中だけで足す（候補の一式の中身を変えない）。`benchmark` にするのは、
    業種の ETF と同じ理由（新しい名前を足すと株価 DB の版が上がる）。候補の判定からは `candidate_run` が外す。
    """
    from src.market.candidate_followup import EXTRA_SERIES

    selected = {item.symbol for item in items if item.status == "selected"}
    left = min(
        EXTRA_SERIES, budget - sum(len(item.modes) for item in items if item.status == "selected")
    )
    extras: dict[str, int] = {}
    for symbol, cik in due:
        if len(extras) >= left:
            break
        if symbol in selected or symbol in extras:
            continue
        security_id = session.scalar(
            select(Security.id).where(Security.symbol == symbol, Security.cik == cik)
        )
        if security_id is not None:
            extras[symbol] = security_id
    # 枠で外れた候補の行が同じ銘柄にあれば、置き換える（1 つの run に、1 銘柄は 1 行だけ）
    kept = [item for item in items if item.symbol not in extras]
    last = max((item.rank for item in items), default=0)
    return (
        *kept,
        *(
            SelectionItem(
                symbol=symbol,
                security_id=security_id,
                basis="benchmark",
                rank=last + number,
                status="selected",
                reason="",
                modes=BENCHMARK_MODES,
            )
            for number, (symbol, security_id) in enumerate(extras.items(), start=1)
        ),
    )


def _has_ok_call(session: Session, run_id: int, symbol: str, mode: str) -> bool:
    return (
        session.execute(
            select(PriceApiCall.id).where(
                PriceApiCall.price_run_id == run_id,
                PriceApiCall.symbol == symbol,
                PriceApiCall.adjustment_mode == mode,
                PriceApiCall.outcome == "ok",
            )
        ).first()
        is not None
    )


def _api_call(
    run_id: int, called_at: datetime, symbol: str, mode: str, *, outcome: str, detail: str
) -> PriceApiCall:
    return PriceApiCall(
        price_run_id=run_id,
        called_at=called_at,
        symbol=symbol,
        adjustment_mode=mode,
        credits=1,
        outcome=outcome,
        detail=detail,
    )


def _fetch_selected(
    session: Session,
    run: PriceFetchRun,
    *,
    client: TwelveDataClient,
    limiter: CreditLimiter,
    now: Callable[[], datetime],
    credits_fn: Callable[[date], int],
    daily_credit_limit: int = DAILY_CREDIT_LIMIT,
) -> int:
    """`selected` の選抜を rank 順に取得する。この呼び出しで ok になった系列数を返す。

    ⚠ ここでの上限判定は「予定外の消費」に対する最後の安全装置（事前の予算計算は
    `_trim_to_budget` が担う）。そのため `daily_credit_limit`（既定は `DAILY_CREDIT_LIMIT`）を
    そのまま使い、`CREDIT_RESERVE` は差し引かない。
    """
    selections = (
        session.execute(
            select(PriceSelection)
            .where(PriceSelection.price_run_id == run.id, PriceSelection.status == "selected")
            .order_by(PriceSelection.rank)
        )
        .scalars()
        .all()
    )

    modes: dict[str, list[str]] = {}
    for symbol, mode in json.loads(run.targets_json):
        modes.setdefault(symbol, []).append(mode)

    fetched = 0
    for selection in selections:
        wanted = modes[selection.symbol]
        outputsize = VALUATION_OUTPUTSIZE if "none" in wanted else run.outputsize
        for mode in sorted(wanted, key=_MODE_ORDER.index):
            if _has_ok_call(session, run.id, selection.symbol, mode):
                continue

            if credits_fn(now().date()) + 1 > daily_credit_limit:
                selection.status = "not_updated"
                selection.reason = _DAILY_CAP_REASON
                session.commit()
                break

            limiter.acquire()
            try:
                bars = client.time_series(selection.symbol, adjust=mode, outputsize=outputsize)
            except TwelveDataAuthError as exc:
                session.add(
                    _api_call(
                        run.id, now(), selection.symbol, mode, outcome="error", detail=str(exc)
                    )
                )
                run.status = "failed"
                session.commit()
                raise
            except TwelveDataError as exc:
                session.add(
                    _api_call(
                        run.id, now(), selection.symbol, mode, outcome="error", detail=str(exc)
                    )
                )
                selection.status = "fetch_failed"
                selection.reason = str(exc)
                session.commit()
                break

            assert selection.security_id is not None  # status='selected' なら必ず引けている
            # D10: 取引中に取ると最新の1本が未確定の当日分になる。保存直前で捨てる
            final_bars = tuple(bar for bar in bars if is_bar_final(bar.bar_date, now_utc=now()))
            if not final_bars:
                session.add(
                    _api_call(
                        run.id,
                        now(),
                        selection.symbol,
                        mode,
                        outcome="error",
                        detail=_NO_FINAL_BAR_REASON,
                    )
                )
                selection.status = "fetch_failed"
                selection.reason = _NO_FINAL_BAR_REASON
                session.commit()
                break

            session.add_all(price_bar_rows(run.id, selection.security_id, mode, final_bars))
            session.add(_api_call(run.id, now(), selection.symbol, mode, outcome="ok", detail=""))
            session.commit()
            fetched += 1

    return fetched


def _status_counts(session: Session, run_id: int) -> dict[str, int]:
    rows = session.execute(
        select(PriceSelection.status, func.count())
        .where(PriceSelection.price_run_id == run_id)
        .group_by(PriceSelection.status)
    ).all()
    return {status: count for status, count in rows}


def _ok_call_count(session: Session, run_id: int) -> int:
    return session.execute(
        select(func.count())
        .select_from(PriceApiCall)
        .where(PriceApiCall.price_run_id == run_id, PriceApiCall.outcome == "ok")
    ).scalar_one()


def _build_summary(
    session: Session, run: PriceFetchRun, *, resumed: bool, fetched_series: int
) -> PriceFetchSummary:
    counts = _status_counts(session, run.id)
    return PriceFetchSummary(
        price_run_id=run.id,
        resumed=resumed,
        fetched_series=fetched_series,
        failed=counts.get("fetch_failed", 0),
        not_updated=counts.get("not_updated", 0),
        excluded_by_cap=counts.get("excluded_by_cap", 0),
    )


def run_price_fetch(
    session: Session,
    *,
    client: TwelveDataClient,
    limiter: CreditLimiter,
    as_of_date: date,
    now: Callable[[], datetime],
    max_candidates: int | None = None,
    used_credits_today: Callable[[date], int] | None = None,
    daily_credit_limit: int = DAILY_CREDIT_LIMIT,
    followup: Sequence[tuple[str, int]] = (),
) -> PriceFetchSummary:
    """`used_credits_today` を渡すと、当日の使用量の取得元を差し替えられる
    （既定は `credits_used_on`＝DB 集計。将来 Twelve Data 側の実使用量を渡すため）。

    `followup` は、答え合わせの結果の日が来た（銘柄, CIK）。取る対象から外れているものだけを足して取る。

    `daily_credit_limit` は 1 日に使ってよいクレジットの上限（既定 800）。Actions は
    端末の分を空けるため小さい値（720）で動かす（P3 判断 21）。事前の予算も取得の途中の
    判定も、この値で決まる。
    """
    credits_fn = used_credits_today or (lambda day: credits_used_on(session, day))

    # 0. 同じ日付の completed run があれば、API を呼ばずにその要約を返す（D5）
    completed = (
        session.execute(
            select(PriceFetchRun).where(
                PriceFetchRun.as_of_date == as_of_date, PriceFetchRun.status == "completed"
            )
        )
        .scalars()
        .first()
    )
    if completed is not None:
        return _build_summary(
            session,
            completed,
            resumed=False,
            fetched_series=_ok_call_count(session, completed.id),
        )

    # 1. running run があれば再開。無ければ選抜を作って新規作成
    running = (
        session.execute(
            select(PriceFetchRun).where(
                PriceFetchRun.as_of_date == as_of_date, PriceFetchRun.status == "running"
            )
        )
        .scalars()
        .first()
    )

    if running is not None:
        run = running
        resumed = True
        # 前回 not_updated で止めた選抜を selected へ戻して再挑戦する（D5 の再開）。
        # `price_api_calls` に ok が残っている系列は _fetch_selected 側でスキップされる
        not_updated_selections = (
            session.execute(
                select(PriceSelection).where(
                    PriceSelection.price_run_id == run.id,
                    PriceSelection.status == "not_updated",
                )
            )
            .scalars()
            .all()
        )
        for selection in not_updated_selections:
            selection.status = "selected"
            selection.reason = ""
        if not_updated_selections:
            session.commit()
    else:
        rotation, multibagger, spy_id = load_targets(session, as_of=now())
        items = select_price_targets(
            rotation,
            multibagger,
            benchmark_security_id=spy_id,
            sectors=sector_targets(session),
            core=core_targets(session),
        )
        items = _apply_candidate_cap(items, max_candidates)
        # 選抜を保存する前に予算を計算し、収まらない候補は excluded_by_cap で間引く
        # （SPY だけで budget を超えるなら run を作らず InsufficientCreditsError）
        budget = daily_credit_limit - credits_fn(now().date()) - CREDIT_RESERVE
        items = _trim_to_budget(items, budget=budget)
        items = add_followups(session, items, followup, budget=budget)

        run = create_price_run(
            session,
            as_of_date=as_of_date,
            items=items,
            started_at=now(),
        )
        resumed = False

    # 2〜5. 選抜を rank 順に取得（TwelveDataAuthError はここで再送出され、下の completed 化を通らない）
    fetched = _fetch_selected(
        session,
        run,
        client=client,
        limiter=limiter,
        now=now,
        credits_fn=credits_fn,
        daily_credit_limit=daily_credit_limit,
    )

    # 6. 完了。ただし not_updated が残るなら running のまま残す（再実行で拾えるように。D5）
    if _status_counts(session, run.id).get("not_updated", 0) > 0:
        session.commit()
    else:
        run.status = "completed"
        run.finished_at = now()
        session.commit()
        prune_price_bars(session)

    return _build_summary(session, run, resumed=resumed, fetched_series=fetched)


def prune_price_bars(session: Session, *, keep_completed: int = 3) -> int:
    """新しい completed run を `keep_completed` 個残し、それより古い run の `price_bars` を消す。

    `price_fetch_runs` / `price_selections` / `price_api_calls` は残す（D7。
    何をいつ取ったかの記録）。消した行数を返す。
    """
    completed_ids = (
        session.execute(
            select(PriceFetchRun.id)
            .where(PriceFetchRun.status == "completed")
            .order_by(PriceFetchRun.as_of_date.desc(), PriceFetchRun.id.desc())
        )
        .scalars()
        .all()
    )
    stale_ids = completed_ids[keep_completed:]
    if not stale_ids:
        return 0

    # DML の戻り値は CursorResult（rowcount を持つ）。`Session.execute` の注釈は Result
    result = cast(
        CursorResult[Any],
        session.execute(delete(PriceBar).where(PriceBar.price_run_id.in_(stale_ids))),
    )
    session.commit()
    return int(result.rowcount or 0)
