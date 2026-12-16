"""データ・設定画面の表示用データを組み立てる。
仕様 docs/specs/2026-07-30-settings-screen-design.md。

数値・日時を文字列にするのはここ（と format.py）だけ。
テンプレートは描くだけにする。
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from types import MappingProxyType

from src.ai.services import resolve_links
from src.browser.runtime import is_browser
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
    ImportFileResultView,
    ImportsSectionView,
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
    imports: ImportsSectionView | None = None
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


def _rules_section(
    instruments: tuple[StoredInstrument, ...], stored: Settings
) -> RulesSectionView:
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
        # 上限2つは DB（stored）。分類一覧も DB（instruments 仕様 3-1）
        rotation_limit_text=fmt.money(stored.rotation_limit_per_holding),
        multibagger_limit_text=fmt.money(stored.multibagger_limit_per_holding),
        limit_note="取得金額ベース",
        count_limit_text=(
            "設けていません"
            if stored.max_holdings is None
            else f"{stored.max_holdings} 銘柄"
        ),
        holdings_rows=holdings_rows,
        candidates_rows=candidates_rows,
        holdings_empty_text=None if holdings_rows else "まだ保有銘柄がありません",
        candidates_empty_text=None if candidates_rows else "要調査銘柄がありません",
    )


def _imports_section(
    dividend_count: int,
    dividend_last_import_at: datetime | None,
    results: tuple[ImportFileResultView, ...],
    price_as_of: date | None,
) -> ImportsSectionView:
    # 最終取込日時は DB の max(imported_at) のみから導出する（仕様どおり）。
    # 設定画面ルートは常にダミーシナリオの snapshot を渡すため、そちらへ
    # フォールバックすると DB未取込時にダミー日時が出てしまう（最終レビュー指摘）
    return ImportsSectionView(
        # ブラウザでは PC の data/imports/ を読めないので、送る形だけを案内する（テンプレートもボタンを出さない）
        how_to_text=(
            "SBI証券からダウンロードした配当金・分配金履歴CSVを、下の「ファイルを選択」から送ります。"
            if is_browser()
            else (
                "SBI証券からダウンロードした配当金・分配金履歴CSVを、下の「ファイルを選択」から送るか、"
                "data/imports/ に置いて「配当CSVを取り込む」を押します。"
            )
        ),
        last_import_text=(
            fmt.ymd_hm(dividend_last_import_at)
            if dividend_last_import_at
            else "まだ取り込みがありません"
        ),
        stored_count_text=(
            f"{dividend_count} 件" if dividend_count else "まだありません"
        ),
        results=results,
        price_as_of_text=fmt.ymd(price_as_of) if price_as_of else "まだ取得がありません",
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


def parse_import_result_params(
    ok: list[str], failed: list[str], none_found: bool
) -> tuple[ImportFileResultView, ...]:
    """クエリパラメータから取込結果の表示を組み立てる。

    形式が崩れた値（手打ちURL等）は黙って無視する（落とさない）。
    """
    if none_found:
        return (
            ImportFileResultView(
                text=(
                    "取り込むCSVが見つかりません。SBI証券の配当金・分配金履歴CSV"
                    "（DISTRIBUTION_*.csv）を data/imports/ に置いてください。"
                ),
                is_error=True,
            ),
        )
    results: list[ImportFileResultView] = []
    for item in ok:
        parts = item.rsplit(":", 2)
        if len(parts) != 3 or not (parts[1].isdigit() and parts[2].isdigit()):
            continue
        file_name, new_count, skipped = parts
        if not file_name:
            continue
        results.append(
            ImportFileResultView(
                text=f"{file_name}: 新規{new_count}件・重複スキップ{skipped}件",
                is_error=False,
            )
        )
    for item in failed:
        file_name, _, message = item.partition(":")
        if not file_name or not message:
            continue
        results.append(
            ImportFileResultView(text=f"{file_name}: {message}", is_error=True)
        )
    return tuple(results)


def build_settings(
    snapshot: PortfolioSnapshot,
    stored: Settings,
    instruments: tuple[StoredInstrument, ...],
    current_path: str = PATH,
    notice: str | None = None,
    dividend_count: int = 0,
    dividend_last_import_at: datetime | None = None,
    import_results: tuple[ImportFileResultView, ...] = (),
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
        rules=_rules_section(instruments, stored),
        imports=_imports_section(
            dividend_count, dividend_last_import_at, import_results, price_as_of
        ),
        changes=_changes_section(rule_changes),
        ai_links=_ai_links_section(ai_links),
    )
