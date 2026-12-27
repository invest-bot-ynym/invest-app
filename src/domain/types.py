"""ホーム画面が受け取る入力型。

サンプルの場面も DB からの組み立ても、この型に流し込む（画面側は出どころを知らない）。

「値が無い」は None で表す。0 と None を混同しないこと。
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from types import MappingProxyType

from src.analysis.concentration import Group
from src.analysis.segments import Segment
from src.domain.signal_board import HoldingSignals


class SecurityKind(StrEnum):
    """銘柄の種類。ETF へ個別企業向けの指標を当てないために持つ。"""

    STOCK = "stock"
    ETF = "etf"


class InstrumentStatus(StrEnum):
    """登録銘柄の立場。保有か、まだ買っていない候補か。

    候補 → 保有への昇格はこの値の UPDATE 1回で済む形にしてある
    （昇格 UI は未実装。instruments 仕様 8章）。
    """

    HOLDING = "holding"
    CANDIDATE = "candidate"


class EntryPriceSource(StrEnum):
    """持っている銘柄の買値（1 株）の出どころ。画面の表示名は `src/domain/labels.py` に置く。"""

    FILL = "fill"  # 約定（実際に買った値段）
    LEGACY_AVERAGE = "legacy_average"  # 旧の平均取得単価から写した値
    CLOSE_REFERENCE = "close_reference"  # 終値を参考に置いた値
    UNKNOWN = "unknown"  # 不明


@dataclass(frozen=True)
class ThesisNotes:
    """投資理由・継続条件・見直し条件・売却理由（自由文・任意。4a）。

    4欄すべて None のときは Holding / Candidate に持たせない（None のまま）。
    domain は storage に依存しないため、StoredInstrument からの変換は
    `src/storage/portfolio.py` 側（`_thesis_notes`）が行う。
    """

    thesis: str | None = None
    hold_conditions: str | None = None
    review_conditions: str | None = None
    exit_reasons: str | None = None

    @property
    def is_empty(self) -> bool:
        return (
            self.thesis is None
            and self.hold_conditions is None
            and self.review_conditions is None
            and self.exit_reasons is None
        )


@dataclass(frozen=True)
class Analysis:
    """その銘柄の分析結果。取得できていなければ Holding.analysis が None になる。"""

    last_analyzed: date | None = None
    thesis: str | None = None
    caution_level: str | None = None
    summary: str | None = None
    has_previous: bool = False


@dataclass(frozen=True)
class Holding:
    """保有銘柄1件。

    segment は持つ目的（枠。core・rotation・multibagger の 3 つの横並び）。
    entry_date（買った日）・entry_price（1 株の買値）・entry_price_source（買値の出どころ）は
    任意。None なのは「ユーザーがまだ登録していない」場合だけ。
    数量・平均取得単価は持たない（分析特化への作り直し）。
    signals は合図の判定の結果。None はまだ組んでいないとき（画面は「データ不足」に落とす）。
    instrument_id は編集の画面への行き先に使う（サンプルは None）。
    """

    ticker: str
    name: str
    segment: Segment
    kind: SecurityKind
    category_label: str
    entry_date: date | None = None
    entry_price: Decimal | None = None
    entry_price_source: EntryPriceSource | None = None
    signals: HoldingSignals | None = None
    analysis: Analysis | None = None
    thesis_notes: ThesisNotes | None = None
    instrument_id: int | None = None


@dataclass(frozen=True)
class Candidate:
    """要調査銘柄1件。

    保有と違い、数量・取得単価・評価損益を持たない。まだ買っていないので
    持ちようがない。持たせると「0株保有している」と読める型になる。

    planned_segment は「買うならどの枠か」の想定であって確定ではない。
    表示では category_label の末尾に「（想定）」を付けて区別する。
    """

    ticker: str
    name: str
    kind: SecurityKind
    planned_segment: Segment
    category_label: str
    price: Decimal | None = None
    target_buy_price: Decimal | None = None
    dividend_yield: Decimal | None = None
    analysis: Analysis | None = None
    missing_notes: tuple[str, ...] = ()
    thesis_notes: ThesisNotes | None = None


# 設定値の範囲（両端を含む）。画面の入力の検査も、ここを読む
SETTING_RANGES: Mapping[str, tuple[int, int]] = MappingProxyType(
    {
        "rotation_stop_pct": (1, 99),
        "rotation_trail_pct": (1, 99),
        "rotation_timeout_days": (1, 999),
        "multibagger_drawdown_pct": (1, 99),
        "multibagger_share_increase_pct": (1, 99),
        "multibagger_vti_lag_years": (1, 9),
        "earnings_risk_days": (1, 999),
        "rotation_surge_pct": (1, 999),
        "multibagger_surge_pct": (1, 999),
        "switch_margin_pt": (1, 99),
        "candidate_count": (1, 99),
        "trade_cost_milli_pct": (0, 99_999),
        "gain_tax_milli_pct": (0, 99_999),
        "dividend_tax_us_milli_pct": (0, 99_999),
        "dividend_tax_jp_milli_pct": (0, 99_999),
    }
)


@dataclass(frozen=True)
class Settings:
    """ユーザーが変更する運用ルール。コードへ直接書かない（CLAUDE.md）。

    既定値と根拠は作り直しの設計（`docs/specs/2026-12-20-analysis-rebuild-design.md`）の 16 章。
    1 銘柄あたりの上限の金額と保有の数の上限は持たない（分析特化への作り直し）。
    """

    # rotation の売りの線（買値から・買ってからの高値から。%）と、時間切れの取引日数
    rotation_stop_pct: int = 5
    rotation_trail_pct: int = 10
    rotation_timeout_days: int = 60
    # multibagger の見直しの合図: 高値からの下げ（%）・株式数の増加（%）・VTI に負けた回数（年）
    multibagger_drawdown_pct: int = 30
    multibagger_share_increase_pct: int = 5
    multibagger_vti_lag_years: int = 2
    # 仮説の崩れと停滞を見直しの合図に出すか（DB の列が NULL の行は「出す」）
    thesis_signals_enabled: bool = True
    # 決算が「近い」と言う営業日数
    earnings_risk_days: int = 5
    # ゲージが「あふれる」買値からの伸び（%。④のデザインで使う。まだ画面に出さない）
    rotation_surge_pct: int = 30
    multibagger_surge_pct: int = 100
    # 候補と成績の画面で使う。候補を出す数と率は設定の画面に出す（乗り換えの合図と差は出さない）。
    # 率は千分の 1 % の整数（0.22% = 220）
    switch_signal_enabled: bool = False
    switch_margin_pt: int = 20
    candidate_count: int = 10
    trade_cost_milli_pct: int = 220
    gain_tax_milli_pct: int = 20_315
    dividend_tax_us_milli_pct: int = 10_000
    dividend_tax_jp_milli_pct: int = 20_315

    def __post_init__(self) -> None:
        for name, (low, high) in SETTING_RANGES.items():
            value = getattr(self, name)
            if not low <= value <= high:
                raise ValueError(f"{name} は {low}〜{high} でなければならない: {value}")


DEFAULT_SETTINGS = Settings()


@dataclass(frozen=True)
class PreviousValues:
    """error のときに出す前回値。取得日時が分からないなら作らない。

    評価額の合計は持たない（金額を外した）。前回の正常なデータの時点だけを持つ。
    """

    as_of: datetime


@dataclass(frozen=True)
class PortfolioSnapshot:
    """画面1枚分の入力。"""

    holdings: tuple[Holding, ...] = ()
    candidates: tuple[Candidate, ...] = ()
    # 偽なら「候補0件」ではなく「候補を読めなかった」。混同すると、候補が
    # 読めないだけの人に「まだ何も登録していません」と出る（仕様 3-1-1）
    candidates_readable: bool = True
    settings: Settings = field(default_factory=Settings)
    is_loading: bool = False
    base_data_readable: bool = True
    data_as_of: date | None = None
    updated_at: datetime | None = None
    # 保有データを取り込んだ時点。updated_at（市場データの時点）とは別概念。
    # 混ぜない（設定仕様 3-2）
    last_import_at: datetime | None = None
    previous: PreviousValues | None = None
    # 足が確定しているはずの最新の取引日（判定が追いついているかの基準）
    expected_day: date | None = None
    error_unavailable_items: tuple[str, ...] = ()
    is_sample: bool = True
    # 画面を組み立てた日（JST）。「今年」「直近12か月」の基準にする（K2）
    today: date | None = None
    # 持っている銘柄のうち、同じ業種が 2 銘柄以上の組
    same_industry: tuple[Group, ...] = ()
