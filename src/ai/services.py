"""プロンプトを渡す先の外部AIサービス（K9: 設定値にせず定数で持つ）。

リンク先だけは設定で上書きできる（4b 設計 B8）。上書き値の検証・
intent URL の組み立て・画面へ渡す形への解決をここでまとめて持つ。
"""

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

# 上書き URL が置けるホスト（社ごとに固定。任意の URL を置けないようにする。B8）
_ALLOWED_HOSTS: dict[str, str] = {
    "claude": "claude.ai",
    "chatgpt": "chatgpt.com",
    "gemini": "gemini.google.com",
}

_MAX_URL_LENGTH = 500


def validate_link(service: str, raw: str) -> tuple[str | None, str | None]:
    """設定フォームの1社ぶんを検証する。

    戻り値は (正規化した URL か None、エラー文か None)。
    - 空白だけ（空欄含む）は `(None, None)`——既定へ戻す指示として扱う
    - `https://` で始まらない・ホストが社ごとの許可ホストと完全一致しない・
      500 文字を超える、のいずれかは `(None, エラー文)`
    """
    text = raw.strip()
    if not text:
        return None, None
    if len(text) > _MAX_URL_LENGTH:
        return None, f"{_MAX_URL_LENGTH} 文字以内で入力してください"
    if not text.startswith("https://"):
        return None, "https:// で始まる URL を入力してください"
    allowed_host = _ALLOWED_HOSTS.get(service)
    if allowed_host is None:
        return None, "対象外のサービスです"
    try:
        hostname = urlsplit(text).hostname
    except ValueError:
        # 壊れた表記（例 `https://[claude.ai`）は urlsplit が ValueError を出す。500 にせず入力エラーにする
        hostname = None
    if hostname != allowed_host:
        return None, f"{allowed_host} の URL を入力してください"
    return text, None


# アプリを名指しで開く社と、その Android パッケージ名（B8）。
# Claude は通常リンクでアプリのプロジェクトまで開いた（2026-09-25 実機）ので入れない
_APP_PACKAGES: dict[str, str] = {
    "chatgpt": "com.openai.chatgpt",
}

# Gem の URL（`/gem/…`）はアプリが受け取らず、Gemini アプリ・Google アプリの
# どちらを名指ししてもブラウザへ落ちた（2026-09-25 実機）。Gem を設定したときは
# ボタンをアプリの通常画面（通常リンクでアプリが開く）にし、Gem はアプリ内で選ぶ
_GEMINI_APP_HOME = "https://gemini.google.com/app"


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
    """1社ぶんの解決済みリンク（既定 or 設定で上書きされた URL）。"""

    key: str
    label: str
    url: str
    is_custom: bool
    intent_url: str | None = None  # `_APP_PACKAGES` にある社だけ持つ
    app_url: str | None = None  # Gemini に Gem を設定したときだけ持つ（アプリの通常画面）


def resolve_links(saved: Mapping[str, str]) -> tuple[ServiceLink, ...]:
    """保存済みの上書き（行がある社だけ）と既定値から、3社ぶんを解決する。"""
    links: list[ServiceLink] = []
    for service in AI_SERVICES:
        custom = saved.get(service.key)
        is_custom = custom is not None
        url = custom if custom is not None else service.url
        package = _APP_PACKAGES.get(service.key)
        intent_url = app_intent_url(url, package) if package is not None else None
        app_url = _GEMINI_APP_HOME if service.key == "gemini" and is_custom else None
        links.append(
            ServiceLink(
                key=service.key,
                label=service.label,
                url=url,
                is_custom=is_custom,
                intent_url=intent_url,
                app_url=app_url,
            )
        )
    return tuple(links)
