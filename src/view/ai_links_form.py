"""3社を開くリンクの編集フォームの解析と検証（4b 設計 B8）。

文字列 → 保存値への変換はここだけ。検証ルールは `src/ai/services.py` の
`validate_link` を使う（ホスト・https・文字数のルールはあちらが正）。
"""

from collections.abc import Mapping
from dataclasses import dataclass

from src.ai.services import AI_SERVICES, validate_link
from src.view.nav import build_nav
from src.view.sections import NavItem


@dataclass(frozen=True)
class AiLinkFieldView:
    """編集フォームの1項目（1社ぶん）。値は文字列のまま持つ（再表示で入力を保持するため）。"""

    key: str
    label: str
    value: str
    default_url: str
    error: str | None = None


@dataclass(frozen=True)
class AiLinksEditView:
    nav: tuple[NavItem, ...]
    fields: tuple[AiLinkFieldView, ...]


def parse_ai_links_form(
    raw: Mapping[str, str],
) -> tuple[dict[str, str | None] | None, dict[str, str]]:
    """フォーム入力を検証する。NG なら (None, 項目名→文言)。OK なら (社→URLかNone, {})。

    値が空欄なら `None`（既定へ戻す）。`save_ai_links` にそのまま渡せる形にする。
    """
    errors: dict[str, str] = {}
    links: dict[str, str | None] = {}
    for service in AI_SERVICES:
        normalized, error = validate_link(service.key, raw.get(service.key, ""))
        if error is not None:
            errors[service.key] = error
            continue
        links[service.key] = normalized
    if errors:
        return None, errors
    return links, {}


def build_ai_links_edit(
    saved: Mapping[str, str], current_path: str = "/settings"
) -> AiLinksEditView:
    """GET 用。現在の上書き値をフォームの初期値に写す（行が無い社は空欄）。"""
    return AiLinksEditView(
        nav=build_nav(current_path),
        fields=tuple(
            AiLinkFieldView(
                key=service.key,
                label=service.label,
                value=saved.get(service.key, ""),
                default_url=service.url,
            )
            for service in AI_SERVICES
        ),
    )


def build_ai_links_edit_from_raw(
    raw: Mapping[str, str],
    errors: Mapping[str, str],
    current_path: str = "/settings",
) -> AiLinksEditView:
    """検証 NG の再表示用。入力値をそのまま保持する。"""
    return AiLinksEditView(
        nav=build_nav(current_path),
        fields=tuple(
            AiLinkFieldView(
                key=service.key,
                label=service.label,
                value=raw.get(service.key, ""),
                default_url=service.url,
                error=errors.get(service.key),
            )
            for service in AI_SERVICES
        ),
    )
