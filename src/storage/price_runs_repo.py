"""価格 run（price_fetch_runs）の読み出し。設定画面の「価格の最終取得」が使う。

クラウド配置（docs/specs/2026-09-25-cloud-deployment-design.md 4章）では cron が毎日
`prices` を回すので、スマホから「最後に成功した日」を見られるようにする。
"""

from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.storage.models import PriceFetchRun


def latest_completed_price_as_of(session: Session) -> date | None:
    """完了した価格 run のうち最新（id 最大）の基準日。1件も無ければ None。

    running / failed は数えない（失敗した日は古い日付のまま止まって見える＝それが合図）。
    """
    return session.scalar(
        select(PriceFetchRun.as_of_date)
        .where(PriceFetchRun.status == "completed")
        .order_by(PriceFetchRun.id.desc())
        .limit(1)
    )
