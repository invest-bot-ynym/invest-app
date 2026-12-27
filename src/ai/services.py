"""AI に渡す文の持って行き先（3 社）。

既定は各社のふつうの新しいチャット。Claude と ChatGPT は、専用のプロジェクト（`docs/ai/common-policy.md`）の
URL を「システム」の画面で入れておくと、そこが開く。Gemini の専用の設定はスキルで、どのチャットでも働くので
URL を持たない。
"""

import re
from collections.abc import Mapping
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

# 専用のプロジェクトを開ける社と、その URL の（ホスト, 道筋の頭）。ほかの URL は受け取らない
PROJECT_PLACES: dict[str, tuple[str, str]] = {
    "claude": ("claude.ai", "/project/"),
    "chatgpt": ("chatgpt.com", "/g/"),
}
# 頭の後ろ: 名前 1 つと、あれば「/project」（ChatGPT）。「..」で別の場所へ出る形は当てはまらない
_PROJECT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9%_~-]*(/project)?/?")
_MAX_URL_LENGTH = 500


def validate_project_url(service: str, raw: str) -> tuple[str | None, str | None]:
    """（保存する URL か None, 誤りの文か None）。空欄は (None, None)＝ふつうのチャットに戻す。

    「?」「#」から後ろは、開くのに要らないので落とす（写したときに付く物を残さない）。
    """
    text = raw.strip()
    if not text:
        return None, None
    host, head = PROJECT_PLACES[service]
    try:
        split = urlsplit(text)
        is_project = (
            split.scheme == "https"
            and split.netloc == host
            and split.path.startswith(head)
            and _PROJECT_NAME.fullmatch(split.path.removeprefix(head)) is not None
        )
    except ValueError:  # 壊れた表記（例 `https://[claude.ai`）
        is_project = False
    if not is_project or len(text) > _MAX_URL_LENGTH:
        return None, f"プロジェクトの URL ではありません（https://{host}{head}… の形です）"
    return f"https://{host}{split.path}", None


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
    is_project: bool = False  # 専用のプロジェクトを開く


def project_urls(saved: Mapping[str, str]) -> dict[str, str]:
    """保存してある URL のうち、今も使える物だけ（前の版で入れた Gem の URL などは使わない）。"""
    found = {
        key: validate_project_url(key, saved[key])[0] for key in PROJECT_PLACES if key in saved
    }
    return {key: url for key, url in found.items() if url is not None}


def service_links(saved: Mapping[str, str] | None = None) -> tuple[ServiceLink, ...]:
    """3 社ぶん。`saved` は社ごとの、専用のプロジェクトの URL。"""
    projects = project_urls(saved or {})
    links: list[ServiceLink] = []
    for service in AI_SERVICES:
        url = projects.get(service.key, service.url)
        package = _APP_PACKAGES.get(service.key)
        links.append(
            ServiceLink(
                key=service.key,
                label=service.label,
                url=url,
                intent_url=None if package is None else app_intent_url(url, package),
                is_project=service.key in projects,
            )
        )
    return tuple(links)
