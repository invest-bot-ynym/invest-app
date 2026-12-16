"""価格 run からテクニカル指標の原値を組み立てる（Phase 3c-3。計画 T2〜T5）。

⚠ 保存しない。価格 run の行（`price_bars`）から毎回同じ値が出る純粋な計算なので、
表を増やさない（計画 T2）。
⚠ 0〜100 への変換と軸の合成はしない（10-17章。3c-5 の担当。計画 T1）。
"""

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from fractions import Fraction
from typing import TypeAlias

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.scoring.price_structure import long_trend_collapse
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
    # `ROTATION_TREND_BREAK`（6-4章）の前段。8指標の充足とは別枠なので
    # `FIELD_NAMES` と `missing` には足さない（9-3章・計画 Task 5）。
    long_trend_collapse: bool | None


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


def _bars(session: Session, run_id: int, security_id: int, mode: str) -> list[PriceBar]:
    return list(
        session.scalars(
            select(PriceBar)
            .where(
                PriceBar.price_run_id == run_id,
                PriceBar.security_id == security_id,
                PriceBar.adjustment_mode == mode,
            )
            .order_by(PriceBar.bar_date)
        ).all()
    )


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


# ⚠ 他モジュール（`src/market/rotation_run.py` 等）から非公開名を import しないための
# 公開エイリアス（rotation 計画 Task 8 注記B）。規則・実装は `_latest_completed_run` と同じ。
latest_completed_price_run = _latest_completed_run


def splits_bars_through(
    session: Session, run_id: int, security_id: int, evaluation_date: date
) -> list[PriceBar]:
    """分割調整後（`splits`）の日足のうち、評価日以前だけを日付順で返す（rotation 計画 Task 8）。

    `_bars` の薄い公開版。評価日より後のバーは使わない理由は `_inputs_for` と同じ
    （1 run は約75分かかり、途中で米国の引けをまたぐと当日分のバーが銘柄によって
    入ったり入らなかったりするため）。
    """
    return [
        bar
        for bar in _bars(session, run_id, security_id, "splits")
        if bar.bar_date <= evaluation_date
    ]


def _benchmark_closes(session: Session, run_id: int) -> dict[date, Fraction]:
    """SPY の `all` の終値（日付 → ドル）。無ければ ValueError（計画 T3・T4）。"""
    benchmark = session.scalars(
        select(PriceSelection).where(
            PriceSelection.price_run_id == run_id,
            PriceSelection.basis == "benchmark",
            PriceSelection.status == "selected",
        )
    ).first()
    if benchmark is None or benchmark.security_id is None:
        raise ValueError(f"価格 run（id={run_id}）に SPY の価格がありません")
    bars = _bars(session, run_id, benchmark.security_id, "all")
    if not bars:
        raise ValueError(f"価格 run（id={run_id}）に SPY の `all` の価格がありません")
    return {bar.bar_date: _dollars(bar.close_micros) for bar in bars}


def _inputs_for(
    session: Session,
    run_id: int,
    selection: PriceSelection,
    *,
    evaluation_date: date,
    trading_days: tuple[date, ...],
    bench: Mapping[date, Fraction],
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
    closes = [_dollars(bar.close_micros) for bar in splits]
    volumes = [bar.volume for bar in splits]

    stock_all = {
        bar.bar_date: _dollars(bar.close_micros)
        for bar in _bars(session, run_id, security.id, "all")
    }
    rs_pp: dict[int, Fraction | None] = {}
    for months in RS_MONTHS:
        start = rs_start_date(evaluation_date, months, trading_days)
        if start is None or start not in stock_all or evaluation_date not in stock_all:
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
        long_trend_collapse=long_trend_collapse(closes),
    )


def benchmark_dates(session: Session, run_id: int) -> tuple[date, ...]:
    """SPY の `all` の足がある日を古い順で返す（SPY が無ければ ValueError。`_benchmark_closes` と同じ規則）。"""
    return tuple(sorted(_benchmark_closes(session, run_id)))


def has_splits_bar(session: Session, run_id: int, security_id: int, day: date) -> bool:
    """その日の `splits` の足があるか（さかのぼりが、判定の前に足の有無を確かめる）。"""
    return (
        session.scalars(
            select(PriceBar.id)
            .where(
                PriceBar.price_run_id == run_id,
                PriceBar.security_id == security_id,
                PriceBar.adjustment_mode == "splits",
                PriceBar.bar_date == day,
            )
            .limit(1)
        ).first()
        is not None
    )


def technical_inputs_for_latest_run(
    session: Session,
    *,
    security_id: int | None = None,
    evaluation_date: date | None = None,
) -> TechnicalRun:
    """最新の価格 run の、SPY 以外の全選定行について原値を組み立てる（計画 T5）。

    `security_id` を渡すとその銘柄の行だけにする（プロンプト画面は1銘柄しか使わない。
    全行だと毎回約15秒かかっていた＝C1 Task 0）。選定に無ければ `results` は空。
    評価日・SPY の扱いは全行のときと同じ（SPY の終値で評価日を決める）。

    `evaluation_date` を渡すと、SPY と銘柄の日足をその日以前で切って計算する
    （P3 Task 2。さかのぼりの 1 日ぶん）。SPY にその日の足が無ければ `ValueError`。
    """
    run = _latest_completed_run(session)
    bench = _benchmark_closes(session, run.id)
    if evaluation_date is not None:
        if evaluation_date not in bench:
            raise ValueError(
                f"価格 run（id={run.id}）の SPY に {evaluation_date} の足がありません"
            )
        bench = {day: close for day, close in bench.items() if day <= evaluation_date}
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
        )
        for selection in selections
    )
    return TechnicalRun(price_run_id=run.id, evaluation_date=evaluation_date, results=results)


@dataclass(frozen=True)
class TechnicalSummary:
    """件数だけの集計（`technicals` コマンドの出力。実データの値は含めない）。"""

    price_run_id: int
    evaluation_date: date
    targets: int
    complete: int  # 全項目がそろった
    partial: int  # 算出したが一部の項目が欠けた
    unavailable: Mapping[str, int]  # 算出しない理由 → 件数
    missing_by_field: Mapping[str, int]  # 欠けた項目 → 件数（FIELD_NAMES の順）


def summarize(run: TechnicalRun) -> TechnicalSummary:
    inputs = [r for r in run.results if isinstance(r, TechnicalInputs)]
    unavailable = Counter(r.reason for r in run.results if isinstance(r, TechnicalUnavailable))
    missing = Counter(name for r in inputs for name in r.missing)
    return TechnicalSummary(
        price_run_id=run.price_run_id,
        evaluation_date=run.evaluation_date,
        targets=len(run.results),
        complete=sum(1 for r in inputs if not r.missing),
        partial=sum(1 for r in inputs if r.missing),
        unavailable=dict(unavailable),
        missing_by_field={name: missing[name] for name in FIELD_NAMES if missing[name]},
    )
