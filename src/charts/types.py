"""グラフ描画（3d）の入力型（計画 `docs/plans/2026-09-24-3d1-price-chart.md`）。

描画（`src/charts/price_chart.py`）と読み出し（`src/market/chart_series.py`）の
両方が使うので、どちらにも属さないここへ置く。
"""

from dataclasses import dataclass
from datetime import date
from fractions import Fraction


@dataclass(frozen=True)
class PriceBarInput:
    """1営業日ぶんの株価（分割調整後＝`splits`）。終値はドル。出来高は欠けうる。"""

    day: date
    close: Fraction
    volume: int | None
