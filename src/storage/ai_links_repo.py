"""3社を開くリンクの上書きの読み書き（4b 設計 B8）。

行が無い社は既定の URL（`src/ai/services.py` の `AI_SERVICES`）を使う——それは
この層の外（画面側）の仕事で、ここは上書き行だけを持つ。`save_ai_links` に
`None` を渡すとその社の行を消して既定へ戻す。日時は naive UTC。commit はこの層が行う。
"""

from collections.abc import Mapping
from datetime import UTC, datetime

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from src.storage.models import AiServiceLink


def _now_naive_utc(now: datetime | None) -> datetime:
    """naive は UTC とみなす（instruments_repo と同じ規約）。"""
    aware = now or datetime.now(UTC)
    if aware.tzinfo is None:
        return aware
    return aware.astimezone(UTC).replace(tzinfo=None)


def load_ai_links(session: Session) -> dict[str, str]:
    """行がある社だけを返す（`{service: url}`）。"""
    rows = session.scalars(select(AiServiceLink)).all()
    return {row.service: row.url for row in rows}


def save_ai_links(
    session: Session, links: Mapping[str, str | None], *, now: datetime | None = None
) -> None:
    """社ごとに保存・削除する。値が `None` ならその社の行を消す（既定へ戻す）。"""
    stamp = _now_naive_utc(now)
    for service, url in links.items():
        if url is None:
            session.execute(delete(AiServiceLink).where(AiServiceLink.service == service))
            continue
        row = session.get(AiServiceLink, service)
        if row is None:
            session.add(AiServiceLink(service=service, url=url, updated_at=stamp))
        else:
            row.url = url
            row.updated_at = stamp
    session.commit()
