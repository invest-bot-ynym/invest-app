"""プロンプトを渡す先の外部AIサービス（K9: 設定値にせず定数で持つ）。

intent URL の組み立てと、画面へ渡す形への組み立てをここでまとめて持つ。
"""

from dataclasses import dataclass
from urllib.parse import quote, urlsplit


@dataclass(frozen=True)
class AiService:
    """外部AIサービスへのリンク1件（既定値）。"""

    key: str      # "claude" / "chatgpt" / "gemini"
    label: str    # "Claude" / "ChatGPT" / "Gemini"
    url: str


AI_SERVICES: tuple[AiService, ...] = (
    AiService("claude", "Claude", "https://claude.ai/new"),
    AiService("chatgpt", "ChatGPT", "https://chatgpt.com/"),
    AiService("gemini", "Gemini", "https://gemini.google.com/app"),
)


# アプリを名指しで開く社と、その Android パッケージ名（B8）。
# Claude は通常リンクでアプリのプロジェクトまで開いた（2026-09-25 実機）ので入れない
_APP_PACKAGES: dict[str, str] = {
    "chatgpt": "com.openai.chatgpt",
}

def app_intent_url(url: str, package: str) -> str:
    """Chrome の intent URL に組み立てる（B8。アプリを名指しで開く）。

    `S.browser_fallback_url` には元の URL をそのまま（URL エンコードして）載せる。
    アプリが無い・アプリがその URL を受け取らないときはそちらへ進む。
    """
    split = urlsplit(url)
    path = split.path or "/"
    query = f"?{split.query}" if split.query else ""
    fallback = quote(url, safe="")
    return (
        f"intent://{split.hostname}{path}{query}"
        f"#Intent;scheme=https;package={package};"
        f"S.browser_fallback_url={fallback};end"
    )


@dataclass(frozen=True)
class ServiceLink:
    """1社ぶんのリンク。"""

    key: str
    label: str
    url: str
    intent_url: str | None = None  # `_APP_PACKAGES` にある社だけ持つ


def service_links() -> tuple[ServiceLink, ...]:
    """既定の URL から3社ぶんを組む。"""
    links: list[ServiceLink] = []
    for service in AI_SERVICES:
        package = _APP_PACKAGES.get(service.key)
        intent_url = app_intent_url(service.url, package) if package is not None else None
        links.append(
            ServiceLink(
                key=service.key,
                label=service.label,
                url=service.url,
                intent_url=intent_url,
            )
        )
    return tuple(links)
