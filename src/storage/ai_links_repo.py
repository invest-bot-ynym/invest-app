"""AI の開き先（社ごとの、専用のプロジェクトの URL）の読み書き。

行が無い社は、ふつうの新しいチャットを開く（`src/ai/services.py`）。`save_ai_links` に None を渡すと、
その社の行を消して既定に戻す。渡さなかった社の行には触れない。日時は naive UTC。commit はこの層が行う。
"""

from collections.abc import Mapping
from datetime import UTC, datetime

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from src.storage.models import AiServiceLink


def load_ai_links(session: Session) -> dict[str, str]:
    """行がある社だけを返す（`{社: URL}`）。"""
    return {row.service: row.url for row in session.scalars(select(AiServiceLink))}


def save_ai_links(
    session: Session, links: Mapping[str, str | None], *, now: datetime | None = None
) -> None:
    stamp = (now or datetime.now(UTC)).astimezone(UTC).replace(tzinfo=None)
    for service, url in links.items():
        row = session.get(AiServiceLink, service)
        if url is None:
            session.execute(delete(AiServiceLink).where(AiServiceLink.service == service))
        elif row is None:
            session.add(AiServiceLink(service=service, url=url, updated_at=stamp))
        elif row.url != url:
            row.url = url
            row.updated_at = stamp
    session.commit()
