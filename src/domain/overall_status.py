"""銘柄カードの総合状態。HOME_SCREEN.md 404-444行の7段階。

バッジは1つだけなので、複数の事情を同時に抱えても優先順位で1つに決める。
上から順に評価し、最初に当てはまったところで止める。

判定の根拠:
- データ不足を最優先 … 値が無い状態で「改善」「悪化」を出すと嘘になる
- 上限超過を注意より上 … 運用ルールの違反であり、放置すると買い増しできない
- 注意を悪化より上 … 「悪化」は数字が示す事実だが、「注意」は人が動く必要がある

評価損益はここに含めない。株価が下がっただけでは ▼ にしない。
損益はカード右上に数値と記号で出ており、総合状態はそれとは別の軸
（投資仮説が保てているか）を表す。
"""

from collections.abc import Sequence

from src.domain.satellite import LimitLevel, SatelliteUsage
from src.domain.types import (
    ALERT_LABEL,
    WORSENING_LABEL,
    Alert,
    Holding,
)
from src.domain.valuation import HoldingValuation
from src.view.badge import Status, StatusBadge

_PREFIX = "総合："


def _alert_order(alert: Alert) -> tuple[int, int, str]:
    """要確認を「重い順」に並べるためのキー。昇順で使う。

    並び順の正本は severity の降順。同じ severity なら AlertKind の固定順、
    その次にティッカーの英字順（HOME_SCREEN.md「同じ順位に複数該当したとき」）。

    ⚠ AlertKind の値そのものを重要度として使わない（2026-09-09 変更）。
    種類を足したり並べ替えたりしても重要度が変わらないようにするため。
    """
    return (-alert.severity, alert.kind, alert.ticker)


def overall_status(
    holding: Holding,
    valuation: HoldingValuation,
    usage: SatelliteUsage | None,
) -> StatusBadge:
    """総合状態を1つ返す。prefix「総合：」を必ず付ける。

    「今日の要確認」の記号とは軸が違うため、軸名を書かないと同じ記号体系で
    違うことを言っているように見える（DESIGN_TOKENS.md「記号は2つの軸で使う」）。
    """
    # 1. 主要な値が取得できていない。要確認の判定が終わっていない場合も含める
    if holding.price is None or valuation.market_value is None or holding.alerts is None:
        return StatusBadge(Status.MISSING, "データ不足", prefix=_PREFIX)

    # 2. サテライト上限を超過している（取得金額ベース）
    if usage is not None and usage.level is LimitLevel.EXCEEDED:
        return StatusBadge(Status.WORSENED, "上限超過", prefix=_PREFIX)

    # 3. 人の確認が必要な項目が1件以上ある
    if holding.alerts:
        heaviest = min(holding.alerts, key=_alert_order)
        return StatusBadge(Status.CAUTION, ALERT_LABEL[heaviest.kind], prefix=_PREFIX)

    # 4. 前回から悪化した項目がある
    if holding.worsenings:
        worst = min(holding.worsenings)
        return StatusBadge(Status.WORSENED, WORSENING_LABEL[worst], prefix=_PREFIX)

    # 5. 前回から改善した項目がある
    if holding.improvements:
        return StatusBadge(Status.IMPROVED, "改善", prefix=_PREFIX)

    # 6. 比較できる前回の分析結果がない。7 と分けること（初回に「変化なし」は嘘）
    if holding.analysis is None or not holding.analysis.has_previous:
        return StatusBadge(Status.UNCHANGED, "比較対象なし", prefix=_PREFIX)

    # 7. 上記のいずれでもない
    return StatusBadge(Status.UNCHANGED, "変化なし", prefix=_PREFIX)


def sorted_alerts(holdings: Sequence[Holding]) -> tuple[Alert, ...]:
    """要確認カードに並べる行。重い順、同順位ならティッカーの英字順。

    並べ方は総合状態バッジの項目選びと同じ `_alert_order` を使う。
    片方だけ直すと、バッジに出る項目と一覧の先頭が食い違う。

    判定できていない銘柄（alerts is None）はここに含めない。
    件数は「判定できた分」だけを数える。
    """
    rows = [alert for h in holdings if h.alerts for alert in h.alerts]
    return tuple(sorted(rows, key=_alert_order))
