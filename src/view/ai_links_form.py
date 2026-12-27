"""AI の開き先の入力（`/system/ai-links`）。Claude と ChatGPT の、専用のプロジェクトの URL を入れる。

置いてある指示の中身と、置き場所の一覧は `docs/ai/common-policy.md`。
"""

from collections.abc import Mapping
from dataclasses import dataclass

from src.ai.services import (
    AI_SERVICES,
    PROJECT_PLACES,
    project_urls,
    validate_project_url,
)
from src.view.nav import FrameView, Tab

_LABEL = {service.key: service.label for service in AI_SERVICES}


@dataclass(frozen=True)
class AiLinkFieldView:
    key: str
    label: str
    value: str
    example: str
    error: str | None = None


@dataclass(frozen=True)
class AiLinksView:
    frame: FrameView
    fields: tuple[AiLinkFieldView, ...]


def parse_ai_links(raw: Mapping[str, str]) -> tuple[dict[str, str | None], dict[str, str]]:
    """（社→URL か None, 社→誤りの文）。誤りが 1 つでもあれば保存しない。"""
    links: dict[str, str | None] = {}
    errors: dict[str, str] = {}
    for key in PROJECT_PLACES:
        url, error = validate_project_url(key, raw.get(key, ""))
        links[key] = url
        if error is not None:
            errors[key] = error
    return links, errors


def build_ai_links(
    values: Mapping[str, str], errors: Mapping[str, str] | None = None
) -> AiLinksView:
    """`values` は欄の値。保存してある値か、検証に落ちたときに送られてきた値。"""
    return AiLinksView(
        frame=FrameView(Tab.SETTINGS, "入力", back_href="/system"),
        fields=tuple(
            AiLinkFieldView(
                key=key,
                label=_LABEL[key],
                value=values.get(key, ""),
                example=f"https://{host}{head}…",
                error=(errors or {}).get(key),
            )
            for key, (host, head) in PROJECT_PLACES.items()
        ),
    )


def ai_links_line(saved: Mapping[str, str]) -> str:
    """「システム」の画面の板に出す、今の開き先。"""
    projects = project_urls(saved)
    if not projects:
        return "ふつうの新しいチャット"
    names = "・".join(_LABEL[key] for key in PROJECT_PLACES if key in projects)
    return f"{names} は専用のプロジェクト"
