"""Worker（Pyodide）から呼ぶ、株価の取得・さかのぼりの保存・API キーの入口（P3 Task 9。判断 12・13・14・26。不変条件 M4・M6）。

Worker の JS（`web/worker/60-prices.js`）が 1 系列ずつ Twelve Data の `time_series` を呼び、応答の状態コードと本文だけをここへ渡す。
解析と保存は PC と同じ関数（`parse_time_series`・`is_bar_final`・`price_fetch` の部品）を使う。順は次のとおり。

1. `price_plan`: 取り直しが要るか、どの系列を取るか（走っている run があれば続きから）。run は取得の対象（`browser_targets`）と
   基準の取引日（`expected_bar_date`）を持って作る（判断 12）
2. `ingest_series`: 1 系列の応答を、run が今の対象・今の基準の取引日と同じときだけ保存する
3. `finish_price_run`: 全系列が取れたら run を完了にする。`dump_prices` で封じて端末に置く
4. `backfill`: 完了した run の日足で、開かなかった日の合図を判定して保存する（`signal_run`。保存した後に Worker が置き場②へ送る）

見送った候補の振り返り（`pass_review_plan`・`pass_review_ingest`・`pass_review_results`）は、ボタンを押したときだけ
取る。値動きはこのモジュールのメモリの中にだけ持ち、どの DB にも書かない。

端末の控え（`dump_prices`・`load_prices`）は端末の鍵（`seal_device`）で封じた `prices.db` そのもの。開けない・版が違うときは空で作る。

⚠ 失敗の文言・記録に、URL・応答の本文・API キーを入れない（M6）。戻り値は固定の語（`ok`・`retry`・`auth`・`failed`・`stale`）と JSON だけ。
引数と戻り値は bytes・str・数・JSON の文字列だけ（`worker_entry` と同じ）。
"""

import hashlib
import json
import math
import os
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from fractions import Fraction
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.analysis.bar_jumps import BarState, classify_bars
from src.domain.types import InstrumentStatus
from src.market.day_walk import MAX_BARS, MIN_BARS
from src.market.performance_inputs import rotation_trades
from src.market.price_fetch import (
    VALUATION_MODES,
    VALUATION_OUTPUTSIZE,
    browser_targets,
    create_price_run,
    price_bar_rows,
    prune_price_bars,
    targets_json,
    valued_holdings,
)
from src.market.price_selection import SelectionItem
from src.market.signal_inputs import (
    COMPARE_SYMBOL,
    load_bars,
    load_run,
    nearest_on_or_before,
)
from src.market.signal_run import backfill_signals, pending_backfill
from src.market.technical_inputs import latest_completed_price_run
from src.market.twelve_data import (
    PriceBarValue,
    TwelveDataAuthError,
    TwelveDataError,
    parse_time_series,
)
from src.market.us_market_calendar import (
    expected_bar_date,
    is_trading_day,
    trading_days,
)
from src.market.us_market_time import is_bar_final
from src.storage import candidate_passes_repo, instruments_repo, settings_repo
from src.storage.config import prices_db_path
from src.storage.models import PriceApiCall, PriceFetchRun, PriceSelection
from src.storage.prices_schema import PRICE_TABLES, PRICES_SCHEMA_VERSION

# 1 端末・1 日（UTC）に送ってよい回数（Worker が端末の記録で数えて `price_plan` に渡す。判断 12）
DAILY_CALL_CAP = 40
# 保留を理由にした取り直しの間隔（完了した run の終わりから）。取り直しても足りないことがあるので、続けて回さない
_REFETCH_FOR_HOLD_AFTER = timedelta(hours=6)
# 応答の本文の大きさの上限（文字数。巨大な本文を JSON として読まない）
_MAX_BODY_CHARS = 8 * 1024 * 1024
_MODES = frozenset({"splits", "none", "all"})
_PRICES_PURPOSE = "prices"
_NO_FINAL_BAR = "確定した日足が無い"
_BAD_KEY = "API キーの形が違います"
_BAD_ARGUMENT = "引数の型か範囲が違います"
# SQLite の INTEGER（符号つき 64 ビット）の最大値。これを超える値は保存できず `OverflowError` になる
_INT64_MAX = 2**63 - 1


class PriceEntryError(ValueError):
    """この入口の失敗。文言は固定で、値（キー・本文）を含めない。"""


# ---- 部品 ----


def _worker_entry() -> Any:
    """`worker_entry`（共有エンジン・端末の鍵）。循環を避けるため、使うときに読み込む。"""
    from src.browser import worker_entry

    return worker_entry


def _session() -> Session:
    session: Session = _worker_entry()._session()
    return session


def _parse_now(now_iso: str) -> datetime:
    """ISO 8601 の日時を naive UTC にする（時差が無ければ UTC とみなす）。"""
    try:
        moment = datetime.fromisoformat(now_iso)
        if moment.tzinfo is not None:
            moment = moment.astimezone(UTC).replace(tzinfo=None)  # 範囲の端では桁あふれ（OverflowError）する
    except (TypeError, ValueError, OverflowError):
        raise PriceEntryError("now_iso が ISO 8601 の日時でない") from None
    return moment


def _check_run_id(run_id: object) -> None:
    """run_id が整数なら SQLite の整数（符号つき 64 ビット）に入る範囲か。外れたら `PriceEntryError`。

    整数でない値は、ここでは通す（`_live_run` が「走っていない run」として `stale` にする）。
    """
    if type(run_id) is int and not -_INT64_MAX - 1 <= run_id <= _INT64_MAX:
        raise PriceEntryError(_BAD_ARGUMENT)


def _check_series_arguments(symbol: object, mode: object, status: object) -> int:
    """`ingest_series` の引数の型と範囲を確かめ、状態コードを整数で返す。外れたら `PriceEntryError`（値を文言に入れない）。

    状態コードは整数か、整数の値の有限の浮動小数（JS の数は 200.0 で届くことがある）。真偽値・文字列・NaN・無限大は受けない。
    """
    if not isinstance(symbol, str) or not isinstance(mode, str):
        raise PriceEntryError(_BAD_ARGUMENT)
    if type(status) is float and math.isfinite(status) and status.is_integer():
        status = int(status)
    if type(status) is not int or not -_INT64_MAX - 1 <= status <= _INT64_MAX:
        raise PriceEntryError(_BAD_ARGUMENT)
    return status


def _iso(day: date | None) -> str | None:
    return None if day is None else day.isoformat()


def _run_pairs(run: PriceFetchRun) -> set[tuple[str, str]]:
    """run を作ったときの取得対象 `{(symbol, mode)}`。"""
    try:
        return {(str(symbol), str(mode)) for symbol, mode in json.loads(run.targets_json)}
    except (ValueError, TypeError):
        return set()


def _ok_pairs(session: Session, run_id: int) -> set[tuple[str, str]]:
    rows = session.execute(
        select(PriceApiCall.symbol, PriceApiCall.adjustment_mode).where(
            PriceApiCall.price_run_id == run_id, PriceApiCall.outcome == "ok"
        )
    ).all()
    return {(symbol, mode) for symbol, mode in rows}


def _ordered_pairs(items: tuple[SelectionItem, ...]) -> list[tuple[str, str]]:
    """取る系列を、選抜の並び（保有 → SPY → VTI）で。"""
    return [(item.symbol, mode) for item in items if item.status == "selected" for mode in item.modes]


def _live_run(session: Session, run_id: object, now: datetime) -> PriceFetchRun | None:
    """`running` で、今の対象・今の基準の取引日と同じ run。違えば（作った後に保有や取引日が変わった）None。"""
    if type(run_id) is not int:
        return None
    run = session.get(PriceFetchRun, run_id)
    if run is None or run.status != "running" or run.as_of_date != expected_bar_date(now):
        return None
    try:
        current = targets_json(browser_targets(session))
    except ValueError:
        return None
    return run if run.targets_json == current else None


def _last_completed(session: Session) -> PriceFetchRun | None:
    return session.scalars(
        select(PriceFetchRun)
        .where(PriceFetchRun.status == "completed")
        .order_by(PriceFetchRun.id.desc())
        .limit(1)
    ).first()


def _plan_json(
    *,
    needed: bool,
    as_of: date,
    last: PriceFetchRun | None,
    run_id: int | None = None,
    outputsize: int = 0,
    series: list[tuple[str, str]] | None = None,
    valued: frozenset[str] = frozenset(),
    blocked: str = "",
) -> str:
    return json.dumps(
        {
            "needed": needed,
            "run_id": run_id,
            "as_of_date": as_of.isoformat(),
            "outputsize": outputsize,
            "series": [
                {"symbol": symbol, "mode": mode, "outputsize": _series_bars(outputsize, symbol, mode, valued)}
                for symbol, mode in (series or [])
            ],
            "blocked": blocked,
            "last": None if last is None else last.as_of_date.isoformat(),
        }
    )


# ---- 計画 ----


def _outputsize(
    instruments: tuple[instruments_repo.StoredInstrument, ...],
    as_of: date,
    trade_starts: Iterable[date] = (),
) -> int:
    """1 系列で取る日足の本数。保有ごとに要る本数の最大を全部の系列に使う（300〜5000）。

    枠や判定の有無を問わず、枠に入った日と買った日の早いほうの 7 日前まで届かせる（日が無ければ登録した日）。
    買値を今の株数の基準に直すのに、買った日の足（`splits` と `none` の比率）がいつも要るため。
    `trade_starts` は終わった乗換の売買の始まりの日（同じ期間の VTI の % を出すのに要る）。
    """
    size = MIN_BARS
    for day in trade_starts:
        size = max(size, len(trading_days(day - timedelta(days=8), as_of)) + 10)
    for instrument in instruments:
        basis_day, _value = instruments_repo.segment_basis(instrument)
        days = [day for day in (basis_day, instrument.entry_date) if day is not None]
        start = min(days or [instrument.created_at.date()]) - timedelta(days=7)
        size = max(size, len(trading_days(start - timedelta(days=1), as_of)) + 10)
    return min(size, MAX_BARS)


def _series_bars(outputsize: int, symbol: str, mode: str, valued: frozenset[str]) -> int:
    """その系列で取る本数。`outputsize` は run の本数（判定に使う）、`valued` は `valued_holdings`（設計 31 章）。"""
    if symbol in valued and mode in VALUATION_MODES:
        return max(outputsize, VALUATION_OUTPUTSIZE)
    return outputsize


def price_plan(now_iso: str, calls_today: int) -> str:
    """株価を取り直すか、取るなら何を取るかの計画（JSON）。

    `{needed, run_id, as_of_date, outputsize, series: [{symbol, mode, outputsize}], blocked, last}`。送る本数は系列の
    `outputsize`（run の `outputsize` は判定に使う本数）。`last` は完了した最新の run の基準の取引日（無ければ null。
    画面の「前回」の表示に使う）。`calls_today` は端末の記録（`prices.db` とは別）の、今日（UTC）の送信の回数。
    規則（最新の run だけを見る）:

    1. 今の対象・基準の取引日が同じ完了した run があり、保留も無ければ `needed: false`
    2. `running` の run があり、対象・基準の取引日が同じで、取得本数が足りていれば、まだ ok でない系列だけ続ける
    3. それ以外の `running` の run は `failed` にして、新しい run を作る
    4. 完了した run があっても保留があれば、全部の対象を取り直す新しい run を作る（欠けた系列だけにはしない）。
       ただし保留を理由にした取り直しは、その run の完了から 6 時間に 1 回まで

    取り直しが要るのにキーが無い（`no-key`）・今日の上限に達している（`daily-cap`）ときは、run を作らず `blocked` を返す。
    新しい run の取得本数は、`_outputsize`（どの保有も起点の日まで届く本数の最大。下限 300・上限 5000）と、
    保留を解くのに要る本数の大きいほう。保留は足の欠けだけ（株価の飛びは、取り直しても直らないので数えない）。
    """
    now = _parse_now(now_iso)
    as_of = expected_bar_date(now)
    with _session() as session:
        items = browser_targets(session)
        wanted = targets_json(items)
        last = _last_completed(session)
        newest = session.scalars(select(PriceFetchRun).order_by(PriceFetchRun.id.desc()).limit(1)).first()
        pending = pending_backfill(session, now=now)
        holdings = tuple(
            instrument
            for instrument in instruments_repo.list_instruments(session)
            if instrument.status is InstrumentStatus.HOLDING
        )
        starts = [trade.start for trade in rotation_trades(session) if trade.start is not None]
        outputsize = max(_outputsize(holdings, as_of, starts), pending.needed_bars)
        same = newest is not None and newest.as_of_date == as_of and newest.targets_json == wanted
        if newest is not None and same and newest.status == "completed":
            recent = newest.finished_at is not None and now - newest.finished_at < _REFETCH_FOR_HOLD_AFTER
            if not pending.held or recent:
                return _plan_json(needed=False, as_of=as_of, last=last)
        resume = newest if newest is not None and same and newest.status == "running" and newest.outputsize >= outputsize else None
        blocked = ""
        if not settings_repo.price_api_key(session):
            blocked = "no-key"
        elif type(calls_today) is not int or calls_today >= DAILY_CALL_CAP:
            blocked = "daily-cap"
        if blocked:
            return _plan_json(needed=True, as_of=as_of, last=last, blocked=blocked)
        valued = valued_holdings(session)
        if resume is not None:
            done = _ok_pairs(session, resume.id)
            remaining = [pair for pair in _ordered_pairs(items) if pair not in done]
            return _plan_json(
                needed=True,
                as_of=as_of,
                last=last,
                run_id=resume.id,
                outputsize=resume.outputsize,
                series=remaining,
                valued=valued,
            )
        for stale in session.scalars(select(PriceFetchRun).where(PriceFetchRun.status == "running")).all():
            stale.status = "failed"
            stale.finished_at = now
        run = create_price_run(
            session,
            as_of_date=as_of,
            items=items,
            started_at=now,
            outputsize=outputsize,
        )
        return _plan_json(
            needed=True,
            as_of=as_of,
            last=last,
            run_id=run.id,
            outputsize=outputsize,
            series=_ordered_pairs(items),
            valued=valued,
        )


# ---- 1 系列の取り込み ----


def _fits_sqlite(bar: PriceBarValue) -> bool:
    """日足の数の欄が、SQLite の整数（符号つき 64 ビット）に入るか。入らない値を保存しようとすると `OverflowError` になる。"""
    numbers = (bar.open_micros, bar.high_micros, bar.low_micros, bar.close_micros, bar.volume)
    return all(value is None or -_INT64_MAX - 1 <= value <= _INT64_MAX for value in numbers)


def _classify(
    status: int, body: str, now: datetime, max_bars: int
) -> tuple[str, tuple[PriceBarValue, ...], str]:
    """応答（状態コードと本文）を（結果, 保存する確定した日足, 記録に残す理由）にする。

    結果は `ok`・`retry`（429）・`auth`（401・403）・`failed`。理由は固定の語で、本文・URL・キーを含めない。
    応答の日足が `max_bars`（その系列に頼んだ本数）より多いとき、数の欄が SQLite の整数に入らないときは `failed`。
    """
    if status in (401, 403):
        return "auth", (), f"HTTP {status}"
    if status == 429:
        return "retry", (), "HTTP 429"
    parsed: object = None
    if isinstance(body, str) and 0 < len(body) <= _MAX_BODY_CHARS:
        try:
            parsed = json.loads(body)
        except (ValueError, RecursionError):
            parsed = None
    try:
        bars = parse_time_series(parsed) if parsed is not None else None
    except TwelveDataAuthError:
        return "auth", (), "認証エラー"
    except TwelveDataError as error:
        if error.code == 429:
            return "retry", (), "429"
        bars = None
    except Exception:  # 想定外の形（巨大な数値など）。理由は固定の語にする
        bars = None
    if status != 200:
        return "failed", (), f"HTTP {status}"
    if bars is None:
        return "failed", (), "応答を解析できない"
    if len(bars) > max_bars:
        return "failed", (), "日足の本数が取得本数を超えている"
    if not all(_fits_sqlite(bar) for bar in bars):
        return "failed", (), "日足の値が範囲外"
    final =tuple(bar for bar in bars if is_bar_final(bar.bar_date, now_utc=now))
    if not final:
        return "failed", (), _NO_FINAL_BAR
    return "ok", final, ""


def ingest_series(run_id: int, symbol: str, mode: str, status: int, body: str, now_iso: str) -> str:
    """1 系列の応答を保存する。戻り値は `ok`・`retry`（429）・`auth`（401・403）・`failed`・`stale`。

    受ける前に、`run_id` の run が `running` で、その run の対象に（symbol, mode）があり、今の `browser_targets` と
    `expected_bar_date(now)` が run と同じことを確かめる。違えば何も保存せず `stale`。呼び出し 1 回につき
    `price_api_calls` に 1 行記録する（本文・URL は残さない）。確定していない足（`is_bar_final` が偽）は捨てる。
    応答の日足がその系列に頼んだ本数（`_series_bars`）より多い・数の欄が SQLite の整数に入らないときは、何も保存せず `failed`。

    引数の型・範囲が違えば（状態コードが数でない・NaN・無限大、run_id が整数の範囲外、symbol・mode が文字列でない）、
    何も変えずに `PriceEntryError`。
    """
    code = _check_series_arguments(symbol, mode, status)
    _check_run_id(run_id)
    now = _parse_now(now_iso)
    with _session() as session:
        run = _live_run(session, run_id, now)
        if run is None or (symbol, mode) not in _run_pairs(run) or mode not in _MODES:
            return "stale"
        if (symbol, mode) in _ok_pairs(session, run.id):
            return "ok"  # 取れている系列は取り直さない（足も入っている）
        asked = _series_bars(run.outputsize, symbol, mode, valued_holdings(session))
        result, bars, reason = _classify(code, body, now, asked)
        selection = session.scalars(
            select(PriceSelection).where(
                PriceSelection.price_run_id == run.id,
                PriceSelection.symbol == symbol,
                PriceSelection.status == "selected",
            )
        ).first()
        if result == "ok" and (selection is None or selection.security_id is None):
            result, reason = "failed", "銘柄が選抜に無い"
        if result == "ok":
            assert selection is not None and selection.security_id is not None
            session.add_all(price_bar_rows(run.id, selection.security_id, mode, bars))
        session.add(
            PriceApiCall(
                price_run_id=run.id,
                called_at=now,
                symbol=symbol,
                adjustment_mode=mode,
                credits=1,
                outcome="ok" if result == "ok" else "error",
                detail=reason,
            )
        )
        session.commit()
        return result


def finish_price_run(run_id: int, now_iso: str) -> str:
    """全系列が ok なら run を完了にして `completed`、残りがあれば `running`、確かめが通らなければ `stale`。

    `ingest_series` と同じ確かめ（今の対象・今の基準の取引日）を通してから行う。`stale` のとき、`running` の run は
    `failed` にする。完了にしたときは、完了した run を 2 つ残して古い日足を消す。
    """
    _check_run_id(run_id)
    now = _parse_now(now_iso)
    with _session() as session:
        run = _live_run(session, run_id, now)
        if run is None:
            stuck = session.get(PriceFetchRun, run_id) if type(run_id) is int else None
            if stuck is not None and stuck.status == "running":
                stuck.status = "failed"
                stuck.finished_at = now
                session.commit()
            return "stale"
        if not _run_pairs(run) <= _ok_pairs(session, run.id):
            return "running"
        run.status = "completed"
        run.finished_at = now
        session.commit()
        prune_price_bars(session, keep_completed=2)
        return "completed"


# ---- さかのぼり ----


def backfill(now_iso: str) -> str:
    """完了した run の日足で、開かなかった日の合図を判定して保存する入口。

    `{stale: false, saved, replaced, held: {銘柄: 日付}, needed_bars, more, latest_trading_day}`。最初に、完了した run の
    対象が今の `browser_targets` と同じことを確かめ、違えば何も保存せず `{"stale": true}`。完了した run が無いとき
    （新しい run が走っている間を含む）は、保存数 0 と `latest_trading_day: null` を返す。
    """
    now = _parse_now(now_iso)
    with _session() as session:
        try:
            price_run = latest_completed_price_run(session)
        except ValueError:
            return json.dumps(
                _backfill_result(saved=0, replaced=0, held={}, needed_bars=MIN_BARS, more=False, latest=None)
            )
        if price_run.targets_json != targets_json(browser_targets(session)):
            return json.dumps({"stale": True})
        summary = backfill_signals(session, now=now)
        return json.dumps(
            _backfill_result(
                saved=summary.saved,
                replaced=summary.replaced,
                held={symbol: day.isoformat() for symbol, day in summary.held.items()},
                needed_bars=summary.needed_bars,
                more=summary.more,
                latest=_iso(summary.latest_trading_day),
            )
        )


def _backfill_result(
    *, saved: int, replaced: int, held: dict[str, str], needed_bars: int, more: bool, latest: str | None
) -> dict[str, Any]:
    return {
        "stale": False,
        "saved": saved,
        "replaced": replaced,
        "held": held,
        "needed_bars": needed_bars,
        "more": more,
        "latest_trading_day": latest,
    }


# ---- 見送った候補の振り返り（作り直し② C 部。メモリの中だけで、DB には書かない）----

# `pass_review_ingest` の状態コードに渡すと「今日の上限で送らなかった」（Worker が途中で上限に達したとき）
PASS_NOT_SENT = -1
_PASS_LIMIT = 10
# 1 系列で取る本数の下限
_PASS_MIN_BARS = 30
_MICROS = 1_000_000
_PASS_FAILED = "取得できませんでした"
_PASS_OFFLINE = "通信できませんでした"
_PASS_CAPPED = "今日の取得の上限です"
_PASS_NO_KEY = "株価の API キーが未登録か、違います"  # 殻の株価の 1 行（`priceStatusText`）と同じ文
_PASS_NO_START = "見送った日の株価がありません"
# 起点の足から何営業日後の値も出すか（約 1 週間と約 1 か月）
_PASS_STEPS = (5, 20)


@dataclass(frozen=True)
class PassStep:
    """見送ってから `days` 営業日後までの値動き。その日の足が無ければ None。"""

    days: int
    move: Fraction | None
    vti: Fraction | None


@dataclass(frozen=True)
class PassReviewResult:
    """見送り 1 件の、その後の値動き。`reason` が空でなければ出せなかった理由。

    `ticker`・`passed_on` は、同じ番号の別の行（取り消した後の付け直し）に出さないための照合の印。
    """

    ticker: str
    passed_on: date
    move: Fraction | None = None
    vti: Fraction | None = None  # 同じ始まりと終わりの日の VTI。出せなければ None
    reason: str = ""
    through: date | None = None  # 終わりの足の日。大きく動いてまだ確かめられない足があると、最新の取引日より前になる
    steps: tuple[PassStep, ...] = ()  # もう来た日の分だけ


@dataclass
class _PassBatch:
    """1 回の振り返りの取得の途中の状態。"""

    passes: tuple[candidate_passes_repo.StoredPass, ...]
    outputsize: int
    vti: Mapping[date, Fraction]  # 端末の足。VTI を取ったら、取った足に替える
    pending: set[str]  # まだ取り込んでいない銘柄


_pass_batch: _PassBatch | None = None
_pass_results: dict[int, PassReviewResult] = {}


def _mark_passes(batch: _PassBatch, symbols: Iterable[str], reason: str) -> None:
    wanted = set(symbols)
    for row in batch.passes:
        if row.ticker in wanted:
            _pass_results[row.id] = PassReviewResult(row.ticker, row.passed_on, reason=reason)


def _device_vti(session: Session) -> dict[date, Fraction]:
    """端末にある VTI の足（完了した run の、分割だけ調整した終値）。無ければ空。"""
    run = load_run(session)
    security_id = None if run is None else run.security_ids.get(COMPARE_SYMBOL)
    if run is None or security_id is None:
        return {}
    return load_bars(session, run.run_id, security_id).splits


def pass_review_plan(now_iso: str, calls_today: int) -> str:
    """見送った候補の値動きを取る計画（JSON）。

    `{outputsize, series: [{symbol, mode}], blocked, skipped: [銘柄]}`。対象は新しい 10 件の見送りの銘柄（重なりは 1 回）。
    端末の VTI の足が、いちばん古い見送りの日まで届かなければ、VTI を先頭に足す。1 日の上限の残りに収まらない分は
    `skipped`。キーが無い（`no-key`）・残りが無い（`daily-cap`）ときは `blocked`。前の回の結果は捨てる。
    """
    global _pass_batch
    now = _parse_now(now_iso)
    as_of = expected_bar_date(now)
    with _session() as session:
        passes = candidate_passes_repo.recent_passes(session, limit=_PASS_LIMIT)
        _pass_results.clear()
        _pass_batch = None
        if not passes:
            return json.dumps({"outputsize": 0, "series": [], "blocked": "", "skipped": []})
        oldest = min(row.passed_on for row in passes)
        outputsize = len(trading_days(oldest - timedelta(days=8), as_of)) + 10
        outputsize = min(max(outputsize, _PASS_MIN_BARS), MAX_BARS)
        symbols = list(dict.fromkeys(row.ticker for row in passes))
        vti = _device_vti(session)
        if nearest_on_or_before(oldest, vti) is None:
            symbols = [COMPARE_SYMBOL, *(s for s in symbols if s != COMPARE_SYMBOL)]
        has_key = bool(settings_repo.price_api_key(session))
    remaining = 0
    if type(calls_today) is int and calls_today >= 0:
        remaining = max(DAILY_CALL_CAP - calls_today, 0)
    blocked = "no-key" if not has_key else "" if remaining else "daily-cap"
    send = [] if blocked else symbols[:remaining]
    skipped = symbols[len(send) :]
    _pass_batch = _PassBatch(passes, outputsize, vti, set(send))
    _mark_passes(_pass_batch, skipped, _PASS_NO_KEY if blocked == "no-key" else _PASS_CAPPED)
    return json.dumps(
        {
            "outputsize": outputsize,
            "series": [{"symbol": symbol, "mode": "splits"} for symbol in send],
            "blocked": blocked,
            "skipped": skipped,
        }
    )


def _good_closes(bars: tuple[PriceBarValue, ...]) -> dict[date, Fraction]:
    """取引日の終値。誤りと分かった足と、本物の値動きかまだ分からない足から後は外す（`load_bars` と同じ決まり）。"""
    closes = sorted(
        {
            bar.bar_date: Fraction(bar.close_micros, _MICROS)
            for bar in bars
            if bar.close_micros > 0 and is_trading_day(bar.bar_date)
        }.items()
    )
    states = classify_bars(closes)
    jump = min((day for day, state in states.items() if state is BarState.PENDING), default=None)
    return {
        day: close
        for day, close in closes
        if states[day] is not BarState.BAD and (jump is None or day < jump)
    }


def _pass_result(
    row: candidate_passes_repo.StoredPass,
    closes: Mapping[date, Fraction],
    vti: Mapping[date, Fraction],
    as_of: date,
) -> PassReviewResult:
    """起点は見送った日（以前の 7 日まで）の足、終わりは取った足のいちばん新しい日。VTI も同じ 2 日。

    5・20 営業日後も、同じ起点から数える。`as_of`（足が確定しているはずの最新の取引日）までに来た日は、
    足が無くても出す（近い日で代えず、値を None にする）。
    """
    start = nearest_on_or_before(row.passed_on, closes)
    if start is None:
        return PassReviewResult(row.ticker, row.passed_on, reason=_PASS_NO_START)
    end = max(closes)
    days = trading_days(start, as_of)

    def change(prices: Mapping[date, Fraction], day: date) -> Fraction | None:
        first, last = prices.get(start), prices.get(day)
        return None if first is None or last is None else last / first - 1

    return PassReviewResult(
        row.ticker,
        row.passed_on,
        move=change(closes, end),
        vti=change(vti, end),
        through=end,
        steps=tuple(
            PassStep(count, change(closes, days[count - 1]), change(vti, days[count - 1]))
            for count in _PASS_STEPS
            if len(days) >= count
        ),
    )


def pass_review_ingest(symbol: str, status: int, body: str, now_iso: str) -> str:
    """1 系列の応答から値動きを作る（メモリの中だけ）。戻り値は `ok`・`retry`・`auth`・`failed`・`cap`・`stale`。

    応答の検査と解析は `ingest_series` と同じ（未確定の足を捨てる・大きすぎる応答を拒む・本文を文言に入れない）。
    `auth` と `cap`（状態コードが `PASS_NOT_SENT`）では、まだ取れていない銘柄の全部にその理由を入れる。
    """
    code = _check_series_arguments(symbol, "splits", status)
    now = _parse_now(now_iso)
    batch = _pass_batch
    if batch is None or symbol not in batch.pending:
        return "stale"
    if code == PASS_NOT_SENT:
        _mark_passes(batch, batch.pending, _PASS_CAPPED)
        batch.pending.clear()
        return "cap"
    result, bars, _reason = _classify(code, body, now, batch.outputsize)
    if result == "auth":
        _mark_passes(batch, batch.pending, _PASS_NO_KEY)
        batch.pending.clear()
        return result
    if result != "ok":
        reason = _PASS_OFFLINE if code == 0 else _PASS_FAILED  # 0 は、応答が届かなかった
        _mark_passes(batch, (symbol,), reason)  # 429 は、取り直して取れたら置き換わる
        return result
    batch.pending.discard(symbol)
    closes = _good_closes(bars)
    if symbol == COMPARE_SYMBOL:
        batch.vti = closes  # 先頭に取るので、ほかの銘柄はこの足と比べる
    for row in batch.passes:
        if row.ticker == symbol:
            _pass_results[row.id] = _pass_result(row, closes, batch.vti, expected_bar_date(now))
    return result


def pass_review_results() -> Mapping[int, PassReviewResult]:
    """画面の組み立てが読む（見送りの id → 結果）。"""
    return dict(_pass_results)


# ---- API キー ----


def price_api_key() -> str:
    """登録した Twelve Data の API キー（無ければ空文字）。Worker のメモリだけで使い、HTML・ログに出さない。"""
    with _session() as session:
        return settings_repo.price_api_key(session)


def set_price_api_key(key: str) -> None:
    """API キーを保存する（前後の空白は除く。空文字は消す）。形が違えば `PriceEntryError`（文言にキーを入れない）。"""
    if not isinstance(key, str):  # `str()` にして "None" などを保存しない
        raise PriceEntryError(_BAD_KEY)
    failed = False
    try:
        with _session() as session:
            settings_repo.set_price_api_key(session, key)
    except ValueError:
        failed = True
    if failed:
        raise PriceEntryError(_BAD_KEY) from None


def price_key_hash(salt: bytes) -> str:
    """キーのハッシュ（sha256(salt + キー) の 16 進。キーが無ければ `"absent"`）。2 台が別々にキーを変えたときの判定に使う。

    `salt` は Worker の起動ごとの乱数で、Worker のメモリだけに持つ（キーの値は照合に使えるが、外には出ない。判断 13）。
    """
    key = price_api_key()
    if not key:
        return "absent"
    return hashlib.sha256(bytes(salt) + key.encode("utf-8")).hexdigest()


# ---- 端末の控え ----


def dump_prices() -> bytes:
    """`prices.db` を端末の鍵で封じたもの（IndexedDB の prices に置く）。端末の鍵が無ければ `RuntimeError`。"""
    from src.storage.deps import shared_engine

    shared_engine()  # 表と版を確かめて作る（ファイルが無いまま読まない）
    plain = prices_db_path().read_bytes()
    sealed: bytes = _worker_entry().seal_device(plain, _PRICES_PURPOSE)
    return sealed


def _usable_prices(plain: bytes | None) -> bool:
    """端末の控え（平文の DB）が、今の版の表を持つ壊れていない SQLite か。"""
    if not plain:
        return False
    conn = sqlite3.connect(":memory:")
    try:
        conn.deserialize(plain)
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if not PRICE_TABLES <= tables or "prices_meta" not in tables:
            return False
        row = conn.execute("SELECT version FROM prices_meta WHERE id = 1").fetchone()
        return bool(row is not None and row[0] == PRICES_SCHEMA_VERSION)
    except (sqlite3.Error, ValueError, OverflowError, MemoryError):
        return False
    finally:
        conn.close()


def load_prices(sealed: bytes | None) -> None:
    """端末の控え（`dump_prices` の値）を開いて `prices.db` に置く。無い・開けない・版が違う・壊れているときは空で作る。

    利用者の要求を処理していない間に呼ぶ（Worker の待ち行列。共有エンジンを捨てて置き換える）。
    """
    worker_entry = _worker_entry()
    plain: bytes | None = None
    if sealed is not None:
        try:
            plain = worker_entry.open_device(bytes(sealed), _PRICES_PURPOSE, "current")
        except (worker_entry.UnlockError, RuntimeError, ValueError, TypeError):
            plain = None
    use = plain if plain is not None and _usable_prices(plain) else b""
    worker_entry._drop_engine()
    path = prices_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".replace-tmp")
    tmp.write_bytes(use)
    os.replace(tmp, path)
    for suffix in ("-journal", "-wal", "-shm"):  # 前の DB の残りの記録を、置き換えた DB に使わせない
        Path(str(path) + suffix).unlink(missing_ok=True)
    from src.storage.deps import shared_engine

    shared_engine()  # 空なら表を作る。版が違えば作り直す
