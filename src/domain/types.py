"""ホーム画面が受け取る入力型。

Phase 1 ではダミーデータをここへ流し込む。Phase 2 で DB から作るときも、
この型が境界になるので、画面側は作り直さずに済む。

「値が無い」は None で表す。0 と None を混同しないこと。
「まだ買っていない（0）」と「分からない（None）」はまったく違う意味で、
前者なら上限まで買えることになってしまう（HOME_SCREEN.md 325-333行）。
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import IntEnum, StrEnum
from types import MappingProxyType

from src.view.badge import Status


class Classification(StrEnum):
    """運用区分。ユーザーが変更する値なので、コードへ埋め込まない。"""

    CORE = "core"
    SATELLITE = "satellite"


class SatelliteStrategy(StrEnum):
    """サテライトの保有目的。銘柄の属性ではなく「なぜ持っているか」。

    同じ銘柄でも目的が変われば変更できる。変更すると1銘柄あたりの上限が
    変わる（乗換 → 育成で上限が上がる）。Phase 2 の時点でこの変更に
    ガードは無い。理由と対策は設計書 7章
    （docs/specs/2026-08-12-satellite-strategy-design.md）。
    """

    ROTATION = "rotation"
    MULTIBAGGER = "multibagger"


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


class AlertSeverity(IntEnum):
    """要確認の重要度。数が大きいほど重い（2026-09-09 新設）。

    「何が起きたか」（`AlertKind`）と「どれだけ重いか」を分けるために持つ。
    ⚠ 既定値を持たせない。重要度の割り当ての正本は `ALERT_SEVERITY` だけである。
    """

    HIGH = 3
    MEDIUM = 2
    LOW = 1


class AlertKind(IntEnum):
    """要確認の種類。何が起きたかだけを表す。

    ⚠ 値の大小は重要度ではない（2026-09-09 変更）。重要度は `AlertSeverity` が持つ。
    この並びは、同じ重要度が並んだときの固定の表示順としてだけ使う
    （HOME_SCREEN.md「要確認（順位3）の中の優先順位」）。順序を変えないこと。
    """

    REVIEW_CONDITION = 1
    UNCHECKED_EARNINGS = 2
    LIMIT_APPROACHING = 3
    NEEDS_REANALYSIS = 4
    DIVIDEND_UPDATED = 5


# 種類ごとの重要度。⚠ ここが実装上の唯一の割当元（実装はここだけを見る）。
# 仕様上の正本は HOME_SCREEN.md「要確認（順位3）の中の優先順位」の表。
# ⚠ AlertKind を増やすときに揃えるものの一覧は
# docs/specs/2026-07-29-home-screen-implementation-design.md にある。
# 「直ちに投資判断を見直す / 確認が必要 / 情報更新」の3層に対応させている。
# 上限超過は AlertKind ではなく LimitLevel.EXCEEDED 側で扱うため、ここには無い。
# ⚠ 項目の追加・変更・削除を防いである（この名前への再代入までは防がない）。
# 中身が実行中に変わると、同じ入力から違う並び順が出るため。
ALERT_SEVERITY: Mapping[AlertKind, AlertSeverity] = MappingProxyType(
    {
        AlertKind.REVIEW_CONDITION: AlertSeverity.HIGH,
        AlertKind.UNCHECKED_EARNINGS: AlertSeverity.MEDIUM,
        AlertKind.LIMIT_APPROACHING: AlertSeverity.MEDIUM,
        AlertKind.NEEDS_REANALYSIS: AlertSeverity.MEDIUM,
        AlertKind.DIVIDEND_UPDATED: AlertSeverity.LOW,
    }
)


class WorseningKind(IntEnum):
    """悪化の種類。数が小さいほど重い（HOME_SCREEN.md 437-441行）。"""

    DIVIDEND_CUT = 1
    PAYOUT_RATIO_WORSENED = 2
    OTHER_METRIC_WORSENED = 3


ALERT_LABEL: dict[AlertKind, str] = {
    AlertKind.REVIEW_CONDITION: "見直し条件に該当",
    AlertKind.UNCHECKED_EARNINGS: "決算後未確認",
    AlertKind.LIMIT_APPROACHING: "上限に接近",
    AlertKind.NEEDS_REANALYSIS: "再検証が必要",
    AlertKind.DIVIDEND_UPDATED: "配当情報が更新",
}

# 要確認カードの各行に出る記号。銘柄カードの総合バッジとは軸が違う
# （DESIGN_TOKENS.md「記号は2つの軸で使う」）。一致しなくてよい。
ALERT_STATUS: dict[AlertKind, Status] = {
    AlertKind.REVIEW_CONDITION: Status.WORSENED,
    AlertKind.UNCHECKED_EARNINGS: Status.CAUTION,
    AlertKind.LIMIT_APPROACHING: Status.CAUTION,
    AlertKind.NEEDS_REANALYSIS: Status.CAUTION,
    AlertKind.DIVIDEND_UPDATED: Status.UNCHANGED,
}

WORSENING_LABEL: dict[WorseningKind, str] = {
    WorseningKind.DIVIDEND_CUT: "減配",
    WorseningKind.PAYOUT_RATIO_WORSENED: "配当性向の悪化",
    WorseningKind.OTHER_METRIC_WORSENED: "指標の悪化",
}


@dataclass(frozen=True)
class Alert:
    """要確認の1件。"""

    kind: AlertKind
    ticker: str
    description: str

    @property
    def severity(self) -> AlertSeverity:
        """この要確認の重要度。

        ⚠ 値としては持たせない。持たせると `ALERT_SEVERITY` と食い違いうるため、
        重要度の正本を1つに保てなくなる。未登録の種類はここで KeyError になる。
        """
        return ALERT_SEVERITY[self.kind]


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


def _check_strategy(
    classification: Classification, strategy: SatelliteStrategy | None
) -> None:
    """区分と戦略の組み合わせを検証する。

    ここで止めるのは、Holding / Candidate がダミーデータ・実データ・テストの
    3経路すべてが通る境界だから。経路ごとに検証を書かずに済む。
    """
    if classification is Classification.SATELLITE and strategy is None:
        raise ValueError("サテライトには戦略が必要（乗換 か 育成 のどちらか）")
    if classification is Classification.CORE and strategy is not None:
        raise ValueError(f"コアに戦略は付けられない（渡された値: {strategy}）")


@dataclass(frozen=True)
class Holding:
    """保有銘柄1件。

    quantity と average_cost は「基礎データ」。読み出せない場合は
    PortfolioSnapshot.base_data_readable が偽になり、画面全体が error になる。
    ここが None なのは「ユーザーがまだ登録していない」場合だけで、
    そのときは欠損フラグの扱いになる（HOME_SCREEN.md 112-126行）。
    """

    ticker: str
    name: str
    classification: Classification
    kind: SecurityKind
    category_label: str
    # サテライトのときだけ値を持つ。コアには戦略が無い（上限も無い）
    strategy: SatelliteStrategy | None = None
    quantity: Decimal | None = None
    average_cost: Decimal | None = None
    price: Decimal | None = None
    dividend_per_share_annual: Decimal | None = None
    dividend_yield: Decimal | None = None
    next_dividend_date: date | None = None
    next_dividend_per_share: Decimal | None = None
    alerts: tuple[Alert, ...] | None = None
    worsenings: tuple[WorseningKind, ...] = ()
    improvements: tuple[str, ...] = ()
    analysis: Analysis | None = None
    missing_notes: tuple[str, ...] = ()
    thesis_notes: ThesisNotes | None = None

    def __post_init__(self) -> None:
        _check_strategy(self.classification, self.strategy)


@dataclass(frozen=True)
class Candidate:
    """要調査銘柄1件。

    保有と違い、数量・取得単価・評価損益を持たない。まだ買っていないので
    持ちようがない。持たせると「0株保有している」と読める型になる。

    planned_classification は「買うならどちらか」の想定であって確定ではない。
    表示では category_label の末尾に「（想定）」を付けて区別する。
    """

    ticker: str
    name: str
    kind: SecurityKind
    planned_classification: Classification
    category_label: str
    # 「買うならどちらの戦略か」の想定。planned_classification と同じく確定ではない
    planned_strategy: SatelliteStrategy | None = None
    price: Decimal | None = None
    target_buy_price: Decimal | None = None
    dividend_yield: Decimal | None = None
    analysis: Analysis | None = None
    missing_notes: tuple[str, ...] = ()
    thesis_notes: ThesisNotes | None = None

    def __post_init__(self) -> None:
        _check_strategy(self.planned_classification, self.planned_strategy)


@dataclass(frozen=True)
class Settings:
    """ユーザーが変更する運用ルール。コードへ直接書かない（CLAUDE.md）。

    上限は戦略ごとに持つ。既定値は初期候補であって固定値ではない。
    """

    rotation_limit_per_holding: Decimal = Decimal("30000")
    multibagger_limit_per_holding: Decimal = Decimal("50000")
    # None は「上限を設けない」という決定であって未設定ではない（設定仕様 3-1）
    max_holdings: int | None = None
    # 利益保護の閾値（%）。Rotation R1（設計 9-4）。3値は
    # ready < active < trailing でなければならない
    protection_ready_pct: int = 20
    protection_active_pct: int = 30
    protection_trailing_pct: int = 40
    # 決算接近の Event Risk（R5）が「近い」と判定する営業日数（設計 9-6）
    earnings_risk_days: int = 5

    def __post_init__(self) -> None:
        if not (
            0 < self.protection_ready_pct < self.protection_active_pct
            < self.protection_trailing_pct
        ):
            raise ValueError(
                "利益保護の閾値は 0 < 準備 < 強化 < トレーリング の順で"
                f"なければならない: {self.protection_ready_pct}, "
                f"{self.protection_active_pct}, {self.protection_trailing_pct}"
            )
        if self.earnings_risk_days < 1:
            raise ValueError(
                f"決算接近の営業日数は1以上: {self.earnings_risk_days}"
            )

    def limit_for(self, strategy: SatelliteStrategy) -> Decimal:
        """戦略に対応する1銘柄あたり上限を返す。

        戦略が増えたときに黙って既定へ落ちないよう、全メンバーを明示的に見る。
        上限を取り違えると上限超過の判定がすり抜けるため、静かに間違うより落とす。
        """
        if strategy is SatelliteStrategy.ROTATION:
            return self.rotation_limit_per_holding
        if strategy is SatelliteStrategy.MULTIBAGGER:
            return self.multibagger_limit_per_holding
        raise ValueError(f"未知の戦略: {strategy!r}")


@dataclass(frozen=True)
class PreviousValues:
    """error のときに出す前回値。取得日時が分からないなら作らない。"""

    as_of: datetime
    total_value: Decimal


@dataclass(frozen=True)
class DividendReceipt:
    """配当・分配金の受取1件（SBI の配当CSV由来）。単位は円・税引後。

    集計（年・月・対象銘柄の切り方）は画面の都合なので、ここでは持たせず
    view 側で行う（3d-2 K1）。
    """

    received_on: date
    ticker: str | None
    amount_jpy: Decimal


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
    next_auto_check: datetime | None = None
    last_review_date: date | None = None
    last_review_count: int | None = None
    error_unavailable_items: tuple[str, ...] = ()
    is_sample: bool = True
    # SBI の配当CSVの受取1件ずつ（税引後・円）。CSV 未取込なら None（K3）
    dividend_receipts: tuple[DividendReceipt, ...] | None = None
    # 画面を組み立てた日（JST）。「今年」「直近12か月」の基準にする（K2）
    today: date | None = None
