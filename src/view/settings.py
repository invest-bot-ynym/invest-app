"""データ・設定画面の表示用データを組み立てる。
仕様 docs/specs/2026-07-30-settings-screen-design.md。

数値・日時を文字列にするのはここ（と format.py）だけ。
テンプレートは描くだけにする。
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from types import MappingProxyType

from src.ai.services import resolve_links
from src.domain.labels import CLASSIFICATION_LABEL, chip_label
from src.domain.list_state import ListState, resolve_list_state
from src.domain.types import (
    Classification,
    InstrumentStatus,
    PortfolioSnapshot,
    Settings,
)
from src.storage.instruments_repo import StoredInstrument
from src.storage.rule_changes_repo import StoredRuleChange
from src.view import format as fmt
from src.view.common import SettingsCommon
from src.view.nav import build_nav
from src.view.rule_changes import RuleChangeRowView, build_rule_change_rows
from src.view.sections import (
    AiLinkRowView,
    AiLinksSectionView,
    ClassificationRowView,
    ErrorCardView,
    NavItem,
    RulesSectionView,
)

PATH = "/settings"

_CLASSIFICATION_TOKEN: dict[Classification, str] = {
    Classification.CORE: "core",
    Classification.SATELLITE: "satellite",
}

_NOTICE_TEXTS: dict[str, str] = {
    "saved": "保存しました",
    "created": "登録しました",
    "updated": "変更を保存しました",
    "deleted": "削除しました",
    "ai_links_saved": "保存しました",
}


@dataclass(frozen=True)
class RuleChangesSectionView:
    """変更の記録（全件）。ホームと違い、0件でも節は出す。

    資料室は「調べに来る場所」なので、節が消えると探しに来た人が
    「機能が無い」と読んでしまう。
    """

    rows: tuple[RuleChangeRowView, ...]
    empty_text: str | None
    error_text: str | None = None


@dataclass(frozen=True)
class SettingsView:
    state: ListState
    nav: tuple[NavItem, ...]
    updated_at_text: str | None
    is_sample: bool
    # テンプレートに基本状態の分岐をさせない（仕様 7-3 の踏襲）
    show_skeleton: bool = False
    rules: RulesSectionView | None = None
    # 完了した最新の価格 run の基準日（クラウド配置 設計 4章。cron が動いているかの合図）
    price_as_of_text: str = "まだ取得がありません"
    error: ErrorCardView | None = None
    saved_text: str | None = None
    changes: RuleChangesSectionView | None = None
    ai_links: AiLinksSectionView | None = None


def _instrument_row(stored: StoredInstrument) -> ClassificationRowView:
    label = CLASSIFICATION_LABEL[stored.classification]
    if stored.status is InstrumentStatus.CANDIDATE:
        # まだ買っていない。確定した区分と見分ける（既存規則の踏襲）
        label = f"{label}（想定）"
    return ClassificationRowView(
        ticker=stored.ticker,
        name=stored.name,
        classification_label=label,
        classification_token=_CLASSIFICATION_TOKEN[stored.classification],
        chip_text=chip_label(stored.classification, stored.strategy),
        edit_path=f"/settings/instruments/{stored.id}/edit",
    )


def _rules_section(instruments: tuple[StoredInstrument, ...]) -> RulesSectionView:
    holdings_rows = tuple(
        _instrument_row(i)
        for i in instruments
        if i.status is InstrumentStatus.HOLDING
    )
    candidates_rows = tuple(
        _instrument_row(i)
        for i in instruments
        if i.status is InstrumentStatus.CANDIDATE
    )
    return RulesSectionView(
        # 分類一覧は DB（instruments 仕様 3-1）
        holdings_rows=holdings_rows,
        candidates_rows=candidates_rows,
        holdings_empty_text=None if holdings_rows else "まだ保有銘柄がありません",
        candidates_empty_text=None if candidates_rows else "要調査銘柄がありません",
    )


def _changes_section(
    stored: tuple[StoredRuleChange, ...] | None,
) -> RuleChangesSectionView:
    if stored is None:
        return RuleChangesSectionView(
            rows=(),
            empty_text=None,
            error_text="変更の記録を読み込めませんでした。",
        )
    return RuleChangesSectionView(
        rows=build_rule_change_rows(stored),
        empty_text=None if stored else "まだ記録はありません。",
    )


# 保存したリンクが1つも無い（＝3社とも既定）。None は「読み込めなかった」なので既定値にしない
# （rule_changes の既定 () と明示の None を分けているのと同じ）
_NO_SAVED_LINKS: Mapping[str, str] = MappingProxyType({})


def _ai_links_section(saved: Mapping[str, str] | None) -> AiLinksSectionView:
    if saved is None:
        return AiLinksSectionView(
            rows=(), error_text="AI のリンクを読み込めませんでした。"
        )
    rows = tuple(
        AiLinkRowView(
            label=link.label,
            status_text="設定済み" if link.is_custom else "既定",
        )
        for link in resolve_links(saved)
    )
    return AiLinksSectionView(rows=rows)


def build_settings(
    snapshot: PortfolioSnapshot,
    stored: Settings,
    instruments: tuple[StoredInstrument, ...],
    current_path: str = PATH,
    notice: str | None = None,
    rule_changes: tuple[StoredRuleChange, ...] | None = (),
    ai_links: Mapping[str, str] | None = _NO_SAVED_LINKS,
    price_as_of: date | None = None,
) -> SettingsView:
    state = resolve_list_state(snapshot)
    # loading では最終更新日時も出さない。「いつ時点か」をまだ言い切れない
    show_updated_at = state is not ListState.LOADING
    common: SettingsCommon = {
        "state": state,
        "nav": build_nav(current_path),
        "updated_at_text": (
            fmt.ymd_hm(snapshot.updated_at)
            if show_updated_at and snapshot.updated_at
            else None
        ),
        "is_sample": snapshot.is_sample,
        "saved_text": _NOTICE_TEXTS.get(notice) if notice else None,
    }

    if state is ListState.LOADING:
        return SettingsView(**common, show_skeleton=True)

    if state is ListState.ERROR:
        return SettingsView(
            **common,
            error=ErrorCardView(
                message="データを取得できませんでした。",
                items=snapshot.error_unavailable_items,
                no_previous_note=None,
            ),
        )

    # EMPTY は通常表示。保有0件でもルール自体は存在する（仕様 2章）
    return SettingsView(
        **common,
        rules=_rules_section(instruments),
        price_as_of_text=fmt.ymd(price_as_of) if price_as_of else "まだ取得がありません",
        changes=_changes_section(rule_changes),
        ai_links=_ai_links_section(ai_links),
    )
