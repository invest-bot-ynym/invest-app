"""判定の評価日までの日足を、端末にある最新の価格 run から読み出す（計画 `docs/plans/2026-09-24-3d1-price-chart.md`
Task 4、`docs/specs/2026-09-24-3d-charts-design.md` 3-1。P3 判断 10 で価格 run の番号を持たなくなった）。

チャートに出す価格は、最新の完了した価格 run の `splits`（分割調整後）の日足のうち、
表示中の判定（`rotation_snapshots`）の評価日以前の分。価格 run の日足は端末ごとの `prices.db` にあり、
判定が使った run そのものとは限らない（さかのぼった日の判定も含む）。日足が無い場合は
None を返し、呼び出し側は `PRUNED_NOTE` を表示する。
"""

from datetime import date
from fractions import Fraction

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.charts.types import PriceBarInput
from src.market.technical_inputs import latest_completed_price_run, splits_bars_through
from src.storage.models import PriceSelection

_MICROS_PER_DOLLAR = 1_000_000

PRUNED_NOTE = "この判定の日付までの価格データがこの端末にありません"


def price_series_for_snapshot(
    session: Session,
    *,
    symbol: str,
    evaluation_date: date,
) -> tuple[PriceBarInput, ...] | None:
    """最新の完了した価格 run から、評価日以前の日足（`splits`）を日付順で返す。

    価格 run が無い・完了していない、選定行が無い（`selected` でない・`security_id` が無い）、
    または日足が空なら None。
    """
    try:
        run = latest_completed_price_run(session)
    except ValueError:
        return None
    selection = session.scalars(
        select(PriceSelection).where(
            PriceSelection.price_run_id == run.id,
            PriceSelection.symbol == symbol,
            PriceSelection.status == "selected",
            PriceSelection.security_id.is_not(None),
        )
    ).first()
    if selection is None or selection.security_id is None:
        return None
    bars = splits_bars_through(session, run.id, selection.security_id, evaluation_date)
    if not bars:
        return None
    return tuple(
        PriceBarInput(
            day=bar.bar_date,
            close=Fraction(bar.close_micros, _MICROS_PER_DOLLAR),
            volume=bar.volume,
        )
        for bar in bars
    )
