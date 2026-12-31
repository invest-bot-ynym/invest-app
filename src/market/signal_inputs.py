"""合図の判定に使う足と会社の材料を読む（作り直し② B 部 Task 8。DB には書かない）。

足は、完了した最新の価格 run から、銘柄 × 調整方式ごとに 1 回の問い合わせで全部読む
（端末の Pyodide では、日ごとの問い合わせが遅い）。読むのは終値だけで、数は Fraction。
取引日でない日の足は捨て、1 日だけの誤りの足（`bar_jumps`。片方の系列だけの誤りも）は両方の系列から外す。
"""

from collections.abc import Container
from dataclasses import dataclass
from datetime import date, timedelta
from fractions import Fraction

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.analysis.bar_jumps import BarState, classify_bars, classify_ratios
from src.analysis.price_materials import split_ratios
from src.market import us_market_calendar
from src.storage.models import PriceBar, PriceFetchRun, PriceSelection

BENCHMARK_SYMBOL = "SPY"  # 最新の取引日を決める指数
COMPARE_SYMBOL = "VTI"  # multibagger が比べる相手
# 買った日などの足が無いとき、その日以前の何日（暦の日数）まで戻ってよいか
NEAREST_DAYS = 7

_MICROS = 1_000_000


@dataclass(frozen=True)
class PriceRun:
    run_id: int
    latest: date  # SPY の足のいちばん新しい取引日
    spy_days: frozenset[date]
    security_ids: dict[str, int]  # 銘柄 → security_id（保有と基準の、取れた行だけ）
    outputsize: int  # 判定に使う本数。これより長く取ってある系列もある（`judged_bars`）


@dataclass(frozen=True)
class SeriesBars:
    """1 銘柄の足。日付はどれも取引日で、誤りの足とまだ分からない足は入っていない。"""

    splits: dict[date, Fraction]  # 分割だけ調整した終値
    days: tuple[date, ...]  # splits の日付（古い順）
    raw: dict[date, Fraction]  # 調整なしの終値
    ratios: dict[date, Fraction]  # 調整なし ÷ 分割調整（両方に足がある日だけ）
    bad_days: frozenset[date]
    jump_day: date | None  # この日から後は、本物の値動きかまだ分からない


def nearest_on_or_before(day: date, days: Container[date]) -> date | None:
    """`day` 以前で `days` にあるいちばん近い日（`NEAREST_DAYS` 日前まで）。"""
    for back in range(NEAREST_DAYS + 1):
        found = day - timedelta(days=back)
        if found in days:
            return found
    return None


def load_closes(
    session: Session, run_id: int, security_id: int, mode: str, *, last: int | None = None
) -> dict[date, Fraction]:
    """`last` を渡すと、保存した足のうち新しい `last` 本だけを読む。"""
    rows = session.execute(
        select(PriceBar.bar_date, PriceBar.close_micros)
        .where(
            PriceBar.price_run_id == run_id,
            PriceBar.security_id == security_id,
            PriceBar.adjustment_mode == mode,
            PriceBar.close_micros > 0,  # 0 を捨てる前の版が保存した足が残っていても、判定を止めない
        )
        .order_by(PriceBar.bar_date.desc())
        .limit(last)
    ).all()
    return {
        day: Fraction(micros, _MICROS)
        for day, micros in reversed(rows)
        if us_market_calendar.is_trading_day(day)
    }


def load_run(session: Session) -> PriceRun | None:
    """完了した最新の価格 run。無いか、SPY の足が無ければ None。"""
    found = session.execute(
        select(PriceFetchRun.id, PriceFetchRun.outputsize)
        .where(PriceFetchRun.status == "completed")
        .order_by(PriceFetchRun.id.desc())
        .limit(1)
    ).first()
    if found is None:
        return None
    run_id, outputsize = found
    security_ids = {
        symbol: security_id
        for symbol, security_id in session.execute(
            select(PriceSelection.symbol, PriceSelection.security_id).where(
                PriceSelection.price_run_id == run_id,
                PriceSelection.basis.in_(("holding", "benchmark")),
                PriceSelection.status == "selected",
                PriceSelection.security_id.is_not(None),
            )
        )
        if security_id is not None
    }
    spy_id = security_ids.get(BENCHMARK_SYMBOL)
    if spy_id is None:
        return None
    spy_days = frozenset(load_closes(session, run_id, spy_id, "splits", last=outputsize))
    if not spy_days:
        return None
    return PriceRun(run_id, max(spy_days), spy_days, security_ids, outputsize)


def load_bars(
    session: Session, run_id: int, security_id: int, *, last: int | None = None
) -> SeriesBars:
    """`last` は、系列ごとに読む新しい足の本数（None なら全部）。古い足があると、飛びの見分けの結果が変わりうる。"""
    splits = load_closes(session, run_id, security_id, "splits", last=last)
    raw = load_closes(session, run_id, security_id, "none", last=last)
    # 値段の飛びを外してから、2 つの系列の比の飛び（片方の系列だけの誤り）を外す
    first = classify_bars(tuple(splits.items()))
    kept = [(day, close) for day, close in splits.items() if first[day] is BarState.GOOD]
    ratios = split_ratios(kept, tuple(raw.items()))
    second = classify_ratios(tuple(ratios.items()))
    found = [*first.items(), *second.items()]
    bad = frozenset(day for day, state in found if state is BarState.BAD)
    jump_day = min((day for day, state in found if state is BarState.PENDING), default=None)

    def usable(day: date) -> bool:
        return day not in bad and (jump_day is None or day < jump_day)

    splits = {day: close for day, close in splits.items() if usable(day)}
    return SeriesBars(
        splits=splits,
        days=tuple(splits),
        raw={day: close for day, close in raw.items() if usable(day)},
        ratios={day: ratio for day, ratio in ratios.items() if usable(day)},
        bad_days=bad,
        jump_day=jump_day,
    )


def judged_bars(session: Session, run: PriceRun, security_id: int) -> SeriesBars:
    """合図・候補の比べ・成績に使う足。値段の高さのために長く取った銘柄も、run の本数に切って読む（設計 31 章）。"""
    return load_bars(session, run.run_id, security_id, last=run.outputsize)
