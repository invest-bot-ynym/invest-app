"""R1（利益保護段階）・R2（Trend 健全度）・R5（Event Risk）の純粋関数（設計2章・9-3・9-4・9-6。Phase 3c-6 Task 3）。

値はすべて `Fraction` のまま扱い、丸めない（表示だけで丸める）。
閾値・営業日数 N は呼び出し側（設定 `app_settings`）から渡す。ここに数値を書き足さない。
"""

from dataclasses import dataclass
from datetime import date, timedelta
from enum import IntEnum, StrEnum
from fractions import Fraction

from src.scoring.trend_stage import TrendStage


class ProtectionStage(IntEnum):
    """利益保護段階（大小比較するので IntEnum。9-4章）。"""

    NORMAL = 0
    PROTECTION_READY = 1
    ACTIVE_PROTECTION = 2
    TRAILING_PROTECTION = 3


@dataclass(frozen=True)
class ProtectionThresholds:
    """R1 の閾値（`app_settings` から渡す。初期値 20 / 30 / 40）。"""

    ready_pct: int
    active_pct: int
    trailing_pct: int


def unrealized_gain(close: Fraction | None, average_cost: Fraction | None) -> Fraction | None:
    """含み益率 = 現在値 ÷ 平均取得単価 − 1（2章 R1）。

    平均取得単価が未入力・0以下、または現在値が無いときは `None`（`UNAVAILABLE`）。
    """
    if close is None or average_cost is None or average_cost <= 0:
        return None
    return close / average_cost - 1


def protection_stage(gain: Fraction | None, t: ProtectionThresholds) -> ProtectionStage | None:
    """含み益率から利益保護段階を判定する（2章 R1）。閾値ちょうどは「以上」なので上の段。"""
    if gain is None:
        return None
    if gain >= Fraction(t.trailing_pct, 100):
        return ProtectionStage.TRAILING_PROTECTION
    if gain >= Fraction(t.active_pct, 100):
        return ProtectionStage.ACTIVE_PROTECTION
    if gain >= Fraction(t.ready_pct, 100):
        return ProtectionStage.PROTECTION_READY
    return ProtectionStage.NORMAL


def held_stage(
    current: ProtectionStage | None, previous_max: ProtectionStage | None
) -> ProtectionStage | None:
    """段階は上がる方向にだけ保持する（2章 R1）。

    `current` が `None`（入力欠損）なら `None`（過去の値で埋めない）。
    `previous_max` が無ければ今回の値をそのまま返す。
    """
    if current is None:
        return None
    if previous_max is None:
        return current
    return max(current, previous_max)


class TrendHealth(StrEnum):
    """Trend 健全度（2章 R2）。"""

    NORMAL = "NORMAL"
    WARNING = "WARNING"
    BROKEN = "BROKEN"


def trend_health(stage: TrendStage | None) -> TrendHealth | None:
    """Trend Stage の下降側2段から導く（2章 R2・9-3章）。上昇側6段は `NORMAL`。"""
    if stage is None:
        return None
    if stage is TrendStage.TREND_BROKEN:
        return TrendHealth.BROKEN
    if stage is TrendStage.TREND_WEAKENING:
        return TrendHealth.WARNING
    return TrendHealth.NORMAL


class EventRisk(StrEnum):
    """Event Risk（2章 R5）。"""

    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    EARNINGS_RISK = "EARNINGS_RISK"


def business_days_until(evaluation_date: date, earnings_date: date) -> int | None:
    """評価日の翌日から決算日までの平日数（9-6章。祝日は考えない近似）。

    決算日が評価日と同じなら 0。評価日より前なら `None`（次回決算日として使わない）。
    """
    if earnings_date < evaluation_date:
        return None
    if earnings_date == evaluation_date:
        return 0
    days = 0
    current = evaluation_date + timedelta(days=1)
    while current <= earnings_date:
        if current.weekday() < 5:  # 0=月 ... 4=金、5=土・6=日は除く
            days += 1
        current += timedelta(days=1)
    return days


def event_risk(days: int | None, n: int) -> EventRisk | None:
    """営業日数から Event Risk の状態を判定する（9-6章の表）。"""
    if days is None:
        return None
    if days <= n:
        return EventRisk.EARNINGS_RISK
    if days <= 2 * n:
        return EventRisk.HIGH
    if days <= 4 * n:
        return EventRisk.MEDIUM
    return EventRisk.LOW
