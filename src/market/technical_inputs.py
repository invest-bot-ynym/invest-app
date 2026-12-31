"""価格 run からテクニカル指標の原値を組み立てる（Phase 3c-3。計画 T2〜T5）。

⚠ 保存しない。価格 run の行（`price_bars`）から毎回同じ値が出る純粋な計算なので、
表を増やさない（計画 T2）。
⚠ 0〜100 への変換と軸の合成はしない（10-17章。3c-5 の担当。計画 T1）。
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from fractions import Fraction
from typing import TypeAlias

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.market.price_selection import BENCHMARK_SYMBOL
from src.scoring.technical_indicators import (
    RS_MONTHS,
    Macd,
    average_volume,
    integrate_rs_rotation,
    macd,
    relative_strength_pp,
    rs_start_date,
    simple_moving_average,
    wilder_rsi,
)
from src.storage.models import PriceBar, PriceFetchRun, PriceSelection, Security

_MICROS_PER_DOLLAR = 1_000_000

# 値動きの指標に使う直近の本数。毎日の処理が取る本数（`twelve_data.DEFAULT_OUTPUTSIZE`）と同じにする。
# 端末の足は買った日まで最大 5,000 本あり、全部を使うと、MACD と RSI の分数の桁がふくらんで 1 銘柄に 10 秒以上
# かかる（2026-12-24 に Pyodide で 14 秒だった）
_METRIC_BARS = 300

REASON_ETF = "ETF（保留）"
REASON_NO_CLOSE = "評価日の終値が無い"
REASON_NO_SECURITY = "securities に無い"

# 欠けた項目名の並び（`TechnicalInputs.missing` はこの順に並ぶ）
FIELD_NAMES = (
    "sma50",
    "sma200",
    "rsi14",
    "macd",
    "avg_volume20",
    "avg_volume60",
    *(f"rs_{m}m" for m in RS_MONTHS),
    "rs_rotation",
)


@dataclass(frozen=True)
class TechnicalInputs:
    """1銘柄・1評価時点の原値（0〜100 へ変換する前）。

    値動き用（close・SMA・RSI・MACD・出来高）は `splits`、Relative Strength は
    `all` の系列から出す（4-1-2章）。None は欠損で、その項目名が `missing` に入る。
    """

    security_id: int
    symbol: str
    evaluation_date: date
    close: Fraction
    sma50: Fraction | None
    sma200: Fraction | None
    rsi14: Fraction | None
    macd: Macd | None
    avg_volume20: Fraction | None
    avg_volume60: Fraction | None
    rs_pp: Mapping[int, Fraction | None]  # 1・3・6・12 か月の RS 原値（ポイント）
    rs_rotation: Fraction | None
    missing: tuple[str, ...]


@dataclass(frozen=True)
class TechnicalUnavailable:
    """原値を算出しない銘柄と理由（計画 T3・T5）。

    reason は `excluded_by_cap` / `not_updated` / `fetch_failed`（選定状態そのもの）・
    `ETF（保留）`・`評価日の終値が無い`・`securities に無い`。
    """

    security_id: int | None
    symbol: str
    reason: str


TechnicalResult: TypeAlias = TechnicalInputs | TechnicalUnavailable


@dataclass(frozen=True)
class TechnicalRun:
    price_run_id: int
    evaluation_date: date
    results: tuple[TechnicalResult, ...]


def _bars(
    session: Session, run_id: int, security_id: int, mode: str, *, last: int | None = None
) -> list[PriceBar]:
    """古い順。`last` を渡すと、新しい `last` 本だけを読む。"""
    newest_first = session.scalars(
        select(PriceBar)
        .where(
            PriceBar.price_run_id == run_id,
            PriceBar.security_id == security_id,
            PriceBar.adjustment_mode == mode,
        )
        .order_by(PriceBar.bar_date.desc())
        .limit(last)
    ).all()
    return list(reversed(newest_first))


def _dollars(micros: int) -> Fraction:
    return Fraction(micros, _MICROS_PER_DOLLAR)


def _latest_completed_run(session: Session) -> PriceFetchRun:
    """最新（id 最大）の価格 run。完了していなければ古い run で代用せず ValueError。"""
    latest = session.scalars(
        select(PriceFetchRun).order_by(PriceFetchRun.id.desc()).limit(1)
    ).first()
    if latest is None:
        raise ValueError("price_fetch_runs がありません（先に prices を実行してください）")
    if latest.status != "completed":
        raise ValueError(
            f"最新の価格 run（id={latest.id}）が完了していません（status={latest.status}）。"
            "古い run の価格では代用しません"
        )
    return latest


# ⚠ 他モジュールから非公開名を import しないための
# 公開エイリアス（rotation 計画 Task 8 注記B）。規則・実装は `_latest_completed_run` と同じ。
latest_completed_price_run = _latest_completed_run


def splits_bars_through(
    session: Session, run: PriceFetchRun, security_id: int, evaluation_date: date
) -> list[PriceBar]:
    """分割調整後（`splits`）の日足のうち、評価日以前だけを日付順で返す（rotation 計画 Task 8）。

    長く取った銘柄も、run の本数（`outputsize`）に切る（設計 31 章）。

    `_bars` の薄い公開版。評価日より後のバーは使わない理由は `_inputs_for` と同じ
    （1 run は約75分かかり、途中で米国の引けをまたぐと当日分のバーが銘柄によって
    入ったり入らなかったりするため）。
    """
    return [
        bar
        for bar in _bars(session, run.id, security_id, "splits", last=run.outputsize)
        if bar.bar_date <= evaluation_date
    ]


def _benchmark_closes(session: Session, run_id: int) -> tuple[dict[date, Fraction], bool]:
    """SPY の終値（日付 → ドル）と、それが配当込みか。配当込み（`all`）が無ければ `splits`。どちらも無ければ ValueError。

    端末の run の SPY は `splits` だけで、`all` があるのは core の銘柄と VTI だけ。RS は配当込みどうしで
    比べる指標なので、SPY が `splits` のときは欠損にする（`_inputs_for`）。
    VTI も `benchmark` の行になり、SPY を持っていれば SPY は保有の行になるので、行は銘柄の名前で選ぶ。
    """
    benchmark = session.scalars(
        select(PriceSelection).where(
            PriceSelection.price_run_id == run_id,
            PriceSelection.symbol == BENCHMARK_SYMBOL,
            PriceSelection.status == "selected",
        )
    ).first()
    if benchmark is None or benchmark.security_id is None:
        raise ValueError(f"価格 run（id={run_id}）に SPY の価格がありません")
    for mode in ("all", "splits"):
        bars = _bars(session, run_id, benchmark.security_id, mode)
        if bars:
            return {bar.bar_date: _dollars(bar.close_micros) for bar in bars}, mode == "all"
    raise ValueError(f"価格 run（id={run_id}）に SPY の日足がありません")


def _inputs_for(
    session: Session,
    run_id: int,
    selection: PriceSelection,
    *,
    evaluation_date: date,
    trading_days: tuple[date, ...],
    bench: Mapping[date, Fraction],
    bench_is_total: bool,
) -> TechnicalResult:
    if selection.status != "selected":
        return TechnicalUnavailable(selection.security_id, selection.symbol, selection.status)
    if selection.security_id is None:
        return TechnicalUnavailable(None, selection.symbol, REASON_NO_SECURITY)
    security = session.get(Security, selection.security_id)
    if security is None:
        return TechnicalUnavailable(selection.security_id, selection.symbol, REASON_NO_SECURITY)
    if security.is_etf:
        return TechnicalUnavailable(security.id, selection.symbol, REASON_ETF)

    # 評価日より後のバーは使わない。1 run は約75分かかり、途中で米国の引けをまたぐと
    # SPY より後に取得した銘柄にだけ当日分のバーが入る（計画 T3。Full Review 指摘2）
    splits = [
        bar
        for bar in _bars(session, run_id, security.id, "splits")
        if bar.bar_date <= evaluation_date
    ]
    if not splits or splits[-1].bar_date != evaluation_date:
        return TechnicalUnavailable(security.id, selection.symbol, REASON_NO_CLOSE)
    splits = splits[-_METRIC_BARS:]
    closes =[_dollars(bar.close_micros) for bar in splits]
    volumes = [bar.volume for bar in splits]

    stock_all = {
        bar.bar_date: _dollars(bar.close_micros)
        for bar in _bars(session, run_id, security.id, "all")
    }
    rs_pp: dict[int, Fraction | None] = {}
    for months in RS_MONTHS:
        start = rs_start_date(evaluation_date, months, trading_days)
        if (
            not bench_is_total
            or start is None
            or start not in stock_all
            or evaluation_date not in stock_all
        ):
            rs_pp[months] = None
            continue
        rs_pp[months] = relative_strength_pp(
            stock_all[start], stock_all[evaluation_date], bench[start], bench[evaluation_date]
        )

    # 各指標は1回だけ計算する（MACD は Fraction の再帰が長く重い）
    sma50 = simple_moving_average(closes, 50)
    sma200 = simple_moving_average(closes, 200)
    rsi14 = wilder_rsi(closes)
    macd_value = macd(closes)
    avg_volume20 = average_volume(volumes, 20)
    avg_volume60 = average_volume(volumes, 60)
    rs_rotation = integrate_rs_rotation(rs_pp)
    values: dict[str, object] = {
        "sma50": sma50,
        "sma200": sma200,
        "rsi14": rsi14,
        "macd": macd_value,
        "avg_volume20": avg_volume20,
        "avg_volume60": avg_volume60,
        **{f"rs_{m}m": rs_pp[m] for m in RS_MONTHS},
        "rs_rotation": rs_rotation,
    }
    return TechnicalInputs(
        security_id=security.id,
        symbol=selection.symbol,
        evaluation_date=evaluation_date,
        close=closes[-1],
        sma50=sma50,
        sma200=sma200,
        rsi14=rsi14,
        macd=macd_value,
        avg_volume20=avg_volume20,
        avg_volume60=avg_volume60,
        rs_pp=rs_pp,
        rs_rotation=rs_rotation,
        missing=tuple(name for name in FIELD_NAMES if values[name] is None),
    )


def technical_inputs_for_latest_run(
    session: Session, *, security_id: int | None = None
) -> TechnicalRun:
    """最新の価格 run の、SPY 以外の全選定行について原値を組み立てる（計画 T5）。

    `security_id` を渡すとその銘柄の行だけにする（プロンプト画面は1銘柄しか使わない。
    全行だと毎回約15秒かかっていた＝C1 Task 0）。選定に無ければ `results` は空。
    評価日・SPY の扱いは全行のときと同じ（SPY の終値で評価日を決める）。
    """
    run = _latest_completed_run(session)
    bench, bench_is_total = _benchmark_closes(session, run.id)
    trading_days = tuple(sorted(bench))
    evaluation_date = trading_days[-1]
    query = select(PriceSelection).where(
        PriceSelection.price_run_id == run.id,
        PriceSelection.basis != "benchmark",
    )
    if security_id is not None:
        query = query.where(PriceSelection.security_id == security_id)
    selections = session.scalars(query.order_by(PriceSelection.rank, PriceSelection.id)).all()
    results = tuple(
        _inputs_for(
            session,
            run.id,
            selection,
            evaluation_date=evaluation_date,
            trading_days=trading_days,
            bench=bench,
            bench_is_total=bench_is_total,
        )
        for selection in selections
    )
    return TechnicalRun(price_run_id=run.id, evaluation_date=evaluation_date, results=results)
