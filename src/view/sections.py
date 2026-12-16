"""各セクションの表示用データ。

テンプレートはここにある文字列をそのまま出す。テンプレート側で計算・整形・
分岐（基本状態による出し分け）をしない。数値は必ず Python が文字列にする。
"""

from dataclasses import dataclass

from src.view.badge import StatusBadge
from src.view.dividend_history import DividendHistoryView
from src.view.system_notice import SystemNotice, SystemState


@dataclass(frozen=True)
class NavItem:
    """ボトムナビの1項目。全状態で表示し、操作できる。"""

    label: str
    href: str
    is_current: bool


@dataclass(frozen=True)
class AmountView:
    """金額や率の1つ分。

    値が無いときは text が「? データ不足」になり、金額を出さない。
    内訳が一部欠けているときは badge に `! 一部除外` が入る。
    暫定であることは金額の隣に記号つきで示す。注記だけでは気づかれない。
    """

    text: str
    color_token: str
    screen_reader_label: str
    badge: StatusBadge | None = None
    note: str | None = None


@dataclass(frozen=True)
class AlertRowView:
    """要確認カードの1行。"""

    badge: StatusBadge
    kind_label: str
    ticker: str
    description: str


@dataclass(frozen=True)
class AlertsCardView:
    count_text: str
    criteria_text: str
    rows: tuple[AlertRowView, ...]
    count_badge: StatusBadge
    unjudged_badge: StatusBadge | None = None


@dataclass(frozen=True)
class ZeroCardView:
    count_text: str
    badge: StatusBadge
    count_badge: StatusBadge
    last_review_text: str | None = None


@dataclass(frozen=True)
class MissingCardView:
    count_text: str
    items: tuple[str, ...]
    count_badge: StatusBadge


@dataclass(frozen=True)
class LegendItem:
    """構成バーの1区分。width_percent は CSS の width にそのまま入れる。"""

    color_token: str
    label: str
    amount_text: str
    width_percent: str


@dataclass(frozen=True)
class AssetSummaryView:
    total_value: AmountView
    total_gain: AmountView
    annual_dividend: AmountView
    dividend_basis_note: str
    core: LegendItem | None = None
    satellite: LegendItem | None = None


@dataclass(frozen=True)
class CapacityView:
    """サテライト余力。銘柄カード内の小さいバーにも同じ型を使う。"""

    available: bool
    ratio_text: str
    usage_text: str | None
    bar_color_token: str | None
    bar_width_percent: str
    remaining_text: str | None
    warning: StatusBadge | None = None
    note: str | None = None


@dataclass(frozen=True)
class HoldingsCountView:
    """保有銘柄数の行。色だけで状態を示さない——バッジで記号を併記する。"""

    count_text: str
    warning: StatusBadge | None = None


@dataclass(frozen=True)
class CoreDividendView:
    tickers_text: str
    received: AmountView
    forecast: AmountView
    next_dividend_text: str | None = None
    next_dividend_badge: StatusBadge | None = None
    next_dividend_note: str | None = None
    # 受取の推移（3d-2。設計 2026-09-24-3d-charts-design.md 4-5）。受取が未取込・コアの保有が無いときは None
    history: DividendHistoryView | None = None


@dataclass(frozen=True)
class SummaryView:
    """本件の要点の中身。初期状態は必ず閉じる。"""

    body: str
    thesis_label: str | None
    caution_label: str | None
    footnote: str
    needs_reanalysis: bool


@dataclass(frozen=True)
class HoldingCardView:
    ticker: str
    name: str
    classification_token: str
    category_label: str
    market_value_text: str
    gain: AmountView
    overall: StatusBadge
    alert_count_text: str
    yield_text: str
    last_analyzed_text: str
    thesis_text: str | None = None
    summary: SummaryView | None = None
    capacity: CapacityView | None = None


@dataclass(frozen=True)
class ErrorCardView:
    message: str
    items: tuple[str, ...]
    no_previous_note: str | None = None

    def __post_init__(self) -> None:
        # ⚠ 検証を notice（プロパティ）に任せない。任せると構築は通って
        # 描画で 500 になり、壊れた値を作った場所と落ちる場所が離れる
        if not self.message:
            raise ValueError("message は必須。記号だけのエラーカードは作れない")

    @property
    def notice(self) -> SystemNotice:
        """記号と色は型が決める。生成側（5画面）から渡せる経路を作らない。"""
        return SystemNotice(SystemState.ERROR, self.message)


@dataclass(frozen=True)
class LastValuesView:
    as_of_text: str
    total_value_text: str


@dataclass(frozen=True)
class EmptyCardView:
    message: str
    action_label: str


@dataclass(frozen=True)
class SourceFooterView:
    lines: tuple[str, ...]


# --- 保有・候補画面（/holdings）------------------------------------------------


@dataclass(frozen=True)
class RowValueView:
    """一覧の行の中の1つの値。

    AmountView と分けてある。こちらは並べ替え中かどうか（emphasized）を持ち、
    バッジや注記を持たない。ホームの AmountView に手を入れると、
    既存のマクロと画面に影響が出る。
    """

    text: str
    color_token: str
    screen_reader_label: str
    emphasized: bool = False


@dataclass(frozen=True)
class SortChipView:
    """並べ替えのチップ1つ。<a> として描く。"""

    label: str
    href: str
    is_current: bool


@dataclass(frozen=True)
class SectionEmptyView:
    """節が0件のときの中身。押しても何も起きないボタンにしない。"""

    message: str
    action_label: str
    action_href: str


@dataclass(frozen=True)
class SectionUnreadableView:
    """節を読めなかったときの中身。0件（－）と区別するため記号は ? を使う。"""

    badge: StatusBadge
    message: str


@dataclass(frozen=True)
class HoldingRowView:
    """保有の行。3行に収める。"""

    ticker: str
    name: str
    href: str
    classification_token: str
    category_label: str
    market_value: RowValueView
    gain: RowValueView
    overall: StatusBadge
    # 3行目右は並べ替えの軸で差し替える（利回り or 上限使用率）
    trailing_label: str
    trailing: RowValueView


@dataclass(frozen=True)
class CandidateRowView:
    """候補の行。保有と同じ3行の形にする（見比べるため）。"""

    ticker: str
    name: str
    href: str
    classification_token: str
    category_label: str
    price: RowValueView
    gap: RowValueView
    analysis: StatusBadge
    dividend_yield: RowValueView


@dataclass(frozen=True)
class HoldingsSectionView:
    count_text: str
    chips: tuple[SortChipView, ...] = ()
    rows: tuple[HoldingRowView, ...] = ()
    empty: SectionEmptyView | None = None


@dataclass(frozen=True)
class CandidatesSectionView:
    count_text: str
    chips: tuple[SortChipView, ...] = ()
    rows: tuple[CandidateRowView, ...] = ()
    empty: SectionEmptyView | None = None
    unreadable: SectionUnreadableView | None = None


@dataclass(frozen=True)
class ClassificationRowView:
    """設定画面の分類一覧の1行。値を比べる画面ではないので1行で足りる。"""

    ticker: str
    name: str
    classification_label: str
    classification_token: str
    # 区分だけでは上限額が分からない。戦略まで出す（設計書 6-5）
    chip_text: str
    edit_path: str | None = None


@dataclass(frozen=True)
class RulesSectionView:
    """運用ルール節。空の文言は View が持つ——状態で出たり
    消えたりする文言をテンプレートへ直書きすると、分岐ごと検証できない
    （BROKEN 混入事故の教訓。設定仕様 5章）。"""

    rotation_limit_text: str
    multibagger_limit_text: str
    limit_note: str
    count_limit_text: str
    holdings_rows: tuple[ClassificationRowView, ...] = ()
    candidates_rows: tuple[ClassificationRowView, ...] = ()
    holdings_empty_text: str | None = None
    candidates_empty_text: str | None = None


@dataclass(frozen=True)
class ImportFileResultView:
    """取込直後の1ファイル分の結果表示。"""

    text: str
    is_error: bool


@dataclass(frozen=True)
class ImportsSectionView:
    how_to_text: str  # 取り込み方法の説明
    last_import_text: str  # 最後に取り込んだ日時（またはメッセージ）
    stored_count_text: str  # 保存済みの配当明細の件数
    results: tuple[ImportFileResultView, ...] = ()  # 取込直後だけ入る
    # 完了した最新の価格 run の基準日（クラウド配置 設計 4章。cron が動いているかの合図）
    price_as_of_text: str = "まだ取得がありません"


@dataclass(frozen=True)
class AiLinkRowView:
    """AI のリンク節の1行（1社ぶん。4b 設計 B8）。"""

    label: str
    status_text: str  # "既定" か "設定済み"


@dataclass(frozen=True)
class AiLinksSectionView:
    """AI のリンク節。読めなかったとき（表が無い）は rows が空で error_text が入る。"""

    rows: tuple[AiLinkRowView, ...]
    edit_path: str = "/settings/ai-links/edit"
    error_text: str | None = None


@dataclass(frozen=True)
class LinkChipView:
    """リンク式のチップ1つ（市場タブ・プリセット切替）。<a> として描く。

    holdings の SortChipView と同形だが、あちらは並べ替え専用の名前なので
    共有せずに置く。見た目（.sort-chip）は同じ CSS を使う。"""

    label: str
    href: str
    is_current: bool
