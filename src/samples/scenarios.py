"""ダミーデータ。すべて架空の値（docs/design/SAMPLE_DATA.md）。

Phase 1 では DB にもファイルにも触れない。ここのリテラルだけを使う。
実データを混ぜないこと。
"""

from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from typing import TypedDict, Unpack

from src.domain.types import (
    Alert,
    AlertKind,
    Analysis,
    Candidate,
    Classification,
    DividendReceipt,
    Holding,
    PortfolioSnapshot,
    PreviousValues,
    SatelliteStrategy,
    SecurityKind,
    Settings,
    ThesisNotes,
)

DEFAULT_SCENARIO = "normal"

_DATA_AS_OF = date(2026, 7, 26)
_UPDATED_AT = datetime(2026, 7, 27, 7, 10)
_NEXT_AUTO_CHECK = datetime(2026, 7, 28, 7, 0)
# 「今年」「直近12か月」の基準日（SAMPLE_DATA.md「長期保有の配当の実績」の基準日）
_TODAY = date(2026, 7, 27)

# 配当の受取（円・税引後・架空）。SAMPLE_DATA.md「長期保有の配当の実績」と同じ6件。
# 今年（2026年）の合計 ¥20,180・2025年 ¥10,180（設計 2026-09-24-3d-charts-design.md 4-7）
_DIVIDEND_RECEIPTS = (
    DividendReceipt(date(2025, 12, 15), "SMPA", Decimal("5480")),
    DividendReceipt(date(2025, 12, 26), "SMPE", Decimal("4700")),
    DividendReceipt(date(2026, 3, 10), "SMPA", Decimal("5560")),
    DividendReceipt(date(2026, 3, 30), "SMPE", Decimal("4460")),
    DividendReceipt(date(2026, 6, 12), "SMPA", Decimal("5560")),
    DividendReceipt(date(2026, 6, 28), "SMPE", Decimal("4600")),
)


def _pfe() -> Holding:
    return Holding(
        ticker="SMPA",
        name="サンプル製薬",
        classification=Classification.CORE,
        kind=SecurityKind.STOCK,
        category_label="長期保有・高配当個別株",
        quantity=Decimal("120"),
        average_cost=Decimal("28.50"),
        price=Decimal("26.80"),
        dividend_per_share_annual=Decimal("1.72"),
        dividend_yield=Decimal("6.4"),
        next_dividend_date=date(2026, 9, 5),
        next_dividend_per_share=Decimal("0.43"),
        alerts=(
            Alert(
                AlertKind.REVIEW_CONDITION,
                "SMPA",
                "配当性向が 85% を超えました（現在 88%）",
            ),
        ),
        analysis=Analysis(
            last_analyzed=date(2026, 7, 19),
            thesis="一部弱まっている",
            caution_level="中程度",
            summary=(
                "配当は維持されていますが、配当性向が 88% まで上がりました。"
                "利益に対して配当が重くなってきています。"
                "次の決算でフリーキャッシュフローが戻るかを確認してください。"
            ),
            has_previous=True,
        ),
    )


def _vti() -> Holding:
    return Holding(
        ticker="SMPE",
        name="サンプル全米株式ETF",
        classification=Classification.CORE,
        kind=SecurityKind.ETF,
        category_label="長期保有・インデックスETF",
        quantity=Decimal("45"),
        average_cost=Decimal("268.00"),
        price=Decimal("295.40"),
        dividend_per_share_annual=Decimal("3.85"),
        dividend_yield=Decimal("1.3"),
        next_dividend_date=date(2026, 9, 24),
        alerts=(
            Alert(
                AlertKind.DIVIDEND_UPDATED,
                "SMPE",
                "次回分配金が確定しました（2026-09-24）",
            ),
        ),
        improvements=("増配",),
        analysis=Analysis(
            last_analyzed=date(2026, 7, 19),
            thesis="維持",
            caution_level="低い",
            summary="分配金が前回から増えました。経費率は 0.03% のままです。",
            has_previous=True,
        ),
    )


def _txn(quantity: Decimal = Decimal("60")) -> Holding:
    return Holding(
        ticker="SMPS",
        name="サンプル半導体",
        classification=Classification.SATELLITE,
        kind=SecurityKind.STOCK,
        category_label="乗換戦略",
        strategy=SatelliteStrategy.ROTATION,
        quantity=quantity,
        average_cost=Decimal("182.30"),
        price=Decimal("198.20"),
        dividend_per_share_annual=Decimal("5.44"),
        dividend_yield=Decimal("2.7"),
        alerts=(
            Alert(
                AlertKind.UNCHECKED_EARNINGS,
                "SMPS",
                "2026-07-23 に決算発表。まだ確認していません",
            ),
        ),
        analysis=Analysis(
            last_analyzed=None,
            thesis="維持",
            caution_level="低い",
            summary=(
                "7月23日の決算はまだ確認していません。"
                "株価は取得時より +8.7% です。"
            ),
            has_previous=True,
        ),
    )


def _acme() -> Holding:
    """育成戦略（MULTIBAGGER）の保有銘柄。架空のティッカー・架空の企業。

    チップ3種類（長期保有・乗換戦略・育成戦略）を normal シナリオで並べて
    確認できるようにするために足す（設計書 3-4）。無配なのは、育成戦略の
    銘柄は事業成長そのものが投資根拠であり、配当を評価軸にしないため。
    """
    return Holding(
        ticker="ACME",
        name="アクメ・ロボティクス",
        classification=Classification.SATELLITE,
        kind=SecurityKind.STOCK,
        category_label="育成戦略・成長株",
        strategy=SatelliteStrategy.MULTIBAGGER,
        quantity=Decimal("40"),
        average_cost=Decimal("45.00"),
        price=Decimal("58.30"),
        dividend_per_share_annual=Decimal("0"),
        dividend_yield=Decimal("0"),
        alerts=(),
        analysis=Analysis(
            last_analyzed=date(2026, 7, 20),
            thesis="維持",
            caution_level="低い",
            summary=(
                "産業用ロボット向け新製品の受注が想定通り伸びています。"
                "無配のため、配当ではなく事業成長そのものが投資根拠です。"
            ),
            has_previous=True,
        ),
    )


class _SnapshotOverrides(TypedDict, total=False):
    """`PortfolioSnapshot` の欄を部分的に差し替えるためのキーワード一覧。

    `**kwargs` を dataclass のコンストラクタや `replace` へ転送すると、mypy は
    「全フィールドの型に代入できる単一の型」を要求する（＝`Any` しか満たせない）。
    `Unpack` でキーごとの型を渡すことで、型を弱めずに部分指定を表す。

    ⚠ `PortfolioSnapshot` にフィールドを足したらここにも足すこと。
    """

    holdings: tuple[Holding, ...]
    candidates: tuple[Candidate, ...]
    candidates_readable: bool
    settings: Settings
    is_loading: bool
    base_data_readable: bool
    data_as_of: date | None
    updated_at: datetime | None
    last_import_at: datetime | None
    previous: PreviousValues | None
    next_auto_check: datetime | None
    last_review_date: date | None
    last_review_count: int | None
    error_unavailable_items: tuple[str, ...]
    is_sample: bool
    dividend_receipts: tuple[DividendReceipt, ...] | None
    today: date | None


def _base(**kwargs: Unpack[_SnapshotOverrides]) -> PortfolioSnapshot:
    """既定のスナップショットを作り、渡された欄だけ差し替える。

    ⚠ `dict(...)` に集めて `**` で展開しない。値の型がばらつくと
    `dict[str, object]` に推論され、展開のたびに全欄ぶんの型エラーが出る
    （2026-09-08 に9件を実測）。`replace` なら型が保たれる。
    """
    defaults = PortfolioSnapshot(
        holdings=(_pfe(), _vti(), _txn(), _acme()),
        settings=Settings(),
        data_as_of=_DATA_AS_OF,
        updated_at=_UPDATED_AT,
        next_auto_check=_NEXT_AUTO_CHECK,
        last_review_date=date(2026, 7, 24),
        last_review_count=3,
        is_sample=True,
        dividend_receipts=_DIVIDEND_RECEIPTS,
        today=_TODAY,
    )
    return replace(defaults, **kwargs)


def _no_alerts(holding: Holding) -> Holding:
    return replace(holding, alerts=())


# --- 各シナリオ -------------------------------------------------------------


def _normal() -> PortfolioSnapshot:
    return _base()


def _normal_missing() -> PortfolioSnapshot:
    """SMPA の1株当たり配当が取れず、SMPS の取得単価が未登録。"""
    return _base(
        holdings=(
            replace(
                _pfe(),
                dividend_per_share_annual=None,
                next_dividend_date=None,
                next_dividend_per_share=None,
            ),
            _vti(),
            replace(_txn(), average_cost=None),
        )
    )


def _zero() -> PortfolioSnapshot:
    return _base(holdings=tuple(_no_alerts(h) for h in (_pfe(), _vti(), _txn())))


def _zero_missing() -> PortfolioSnapshot:
    """要確認0件かつ一部欠損。デザインに該当画面がないので実装で作る。"""
    return _base(
        holdings=(
            _no_alerts(_pfe()),
            _no_alerts(replace(_vti(), price=None)),
            _no_alerts(_txn()),
        )
    )


def _error() -> PortfolioSnapshot:
    return _base(
        base_data_readable=False,
        holdings=(),
        previous=PreviousValues(
            as_of=datetime(2026, 7, 26, 7, 5), total_value=Decimal("28207.00")
        ),
        error_unavailable_items=(
            "本日の株価・評価額",
            "要確認の判定",
            "配当の更新有無",
        ),
    )


def _error_no_previous() -> PortfolioSnapshot:
    return replace(_error(), previous=None)


def _empty() -> PortfolioSnapshot:
    return _base(holdings=())


def _loading() -> PortfolioSnapshot:
    """読み込み中。骨組みだけを出し、数値は一切出さない。"""
    return _base(is_loading=True)


def _limit_warning() -> PortfolioSnapshot:
    """SMPS の取得金額を 80% 台にする（132株 × $182.30 = $24,063.60 → 80.2%）。"""
    return _base(holdings=(_pfe(), _vti(), _txn(quantity=Decimal("132"))))


def _limit_exceeded() -> PortfolioSnapshot:
    """SMPS の取得金額を上限超過にする（170株 × $182.30 = $30,991.00 → 103.3%）。"""
    return _base(holdings=(_pfe(), _vti(), _txn(quantity=Decimal("170"))))


def _unjudged() -> PortfolioSnapshot:
    """判定できた分は0件、SMPS だけ判定が終わっていない。"""
    return _base(
        holdings=(
            _no_alerts(_pfe()),
            _no_alerts(_vti()),
            replace(_txn(), alerts=None),
        )
    )


SCENARIOS: dict[str, Callable[[], PortfolioSnapshot]] = {
    "normal": _normal,
    "normal_missing": _normal_missing,
    "zero": _zero,
    "zero_missing": _zero_missing,
    "error": _error,
    "error_no_previous": _error_no_previous,
    "empty": _empty,
    "loading": _loading,
    "limit_warning": _limit_warning,
    "limit_exceeded": _limit_exceeded,
    "unjudged": _unjudged,
}


def get_scenario(name: str) -> PortfolioSnapshot:
    """名前からシナリオを作る。未知の名前は KeyError。"""
    return SCENARIOS[name]()


# --- 保有・候補画面（/holdings）のサンプル ----------------------------------------
# すべて架空の値（docs/design/SAMPLE_DATA.md）。実データを混ぜないこと。

HOLDINGS_DEFAULT_SCENARIO = "normal"


class _CandidateOverrides(TypedDict, total=False):
    """`Candidate` の欄を部分的に差し替えるためのキーワード一覧。

    `**kwargs` を dataclass のコンストラクタや `replace` へ転送すると、mypy は
    「全フィールドの型に代入できる単一の型」を要求する（＝`Any` しか満たせない）。
    `Unpack` でキーごとの型を渡すことで、型を弱めずに部分指定を表す。

    ⚠ `Candidate` にフィールドを足したらここにも足すこと。
    """

    ticker: str
    name: str
    kind: SecurityKind
    planned_classification: Classification
    category_label: str
    planned_strategy: SatelliteStrategy | None
    price: Decimal | None
    target_buy_price: Decimal | None
    dividend_yield: Decimal | None
    analysis: Analysis | None
    missing_notes: tuple[str, ...]
    thesis_notes: ThesisNotes | None


def _ko(**overrides: Unpack[_CandidateOverrides]) -> Candidate:
    defaults = Candidate(
        ticker="KO",
        name="コカ・コーラ",
        kind=SecurityKind.STOCK,
        planned_classification=Classification.CORE,
        category_label="長期保有・高配当個別株",
        price=Decimal("64.20"),
        target_buy_price=Decimal("60.00"),
        dividend_yield=Decimal("3.1"),
        analysis=Analysis(last_analyzed=date(2026, 7, 18), has_previous=False),
    )
    return replace(defaults, **overrides)


def _msft(**overrides: Unpack[_CandidateOverrides]) -> Candidate:
    defaults = Candidate(
        ticker="MSFT",
        name="マイクロソフト",
        kind=SecurityKind.STOCK,
        planned_classification=Classification.SATELLITE,
        category_label="育成戦略・成長株",
        planned_strategy=SatelliteStrategy.MULTIBAGGER,
        price=Decimal("412.00"),
        target_buy_price=Decimal("380.00"),
        dividend_yield=Decimal("0.7"),
        analysis=Analysis(last_analyzed=date(2026, 7, 21), has_previous=False),
    )
    return replace(defaults, **overrides)


def _jnj(**overrides: Unpack[_CandidateOverrides]) -> Candidate:
    defaults = Candidate(
        ticker="JNJ",
        name="ジョンソン・エンド・ジョンソン",
        kind=SecurityKind.STOCK,
        planned_classification=Classification.CORE,
        category_label="長期保有・高配当個別株",
        price=Decimal("158.40"),
        target_buy_price=Decimal("150.00"),
        dividend_yield=Decimal("3.4"),
        analysis=None,  # 未分析
    )
    return replace(defaults, **overrides)


def _schd(**overrides: Unpack[_CandidateOverrides]) -> Candidate:
    defaults = Candidate(
        ticker="SCHD",
        name="シュワブ米国配当株式ETF",
        kind=SecurityKind.ETF,
        planned_classification=Classification.CORE,
        category_label="長期保有・配当ETF",
        price=Decimal("82.10"),
        target_buy_price=Decimal("78.00"),
        dividend_yield=Decimal("3.6"),
        analysis=Analysis(last_analyzed=None, has_previous=False),  # 分析日不明
    )
    return replace(defaults, **overrides)


def _list_base(**overrides: Unpack[_SnapshotOverrides]) -> PortfolioSnapshot:
    defaults = PortfolioSnapshot(
        holdings=(_pfe(), _vti(), _txn(), _acme()),
        candidates=(_ko(), _msft(), _jnj(), _schd()),
        settings=Settings(),
        data_as_of=_DATA_AS_OF,
        updated_at=_UPDATED_AT,
        last_import_at=datetime(2026, 7, 27, 6, 30),
        next_auto_check=_NEXT_AUTO_CHECK,
        is_sample=True,
    )
    return replace(defaults, **overrides)


def _list_normal() -> PortfolioSnapshot:
    return _list_base()


def _list_loading() -> PortfolioSnapshot:
    return _list_base(is_loading=True)


def _list_error() -> PortfolioSnapshot:
    return _list_base(
        base_data_readable=False,
        error_unavailable_items=("保有銘柄の一覧", "保有数量", "取得単価"),
    )


def _list_empty() -> PortfolioSnapshot:
    return _list_base(holdings=(), candidates=(), last_import_at=None)


def _list_holdings_only() -> PortfolioSnapshot:
    return _list_base(candidates=())


def _list_candidates_only() -> PortfolioSnapshot:
    return _list_base(holdings=())


def _list_missing() -> PortfolioSnapshot:
    """並べ替えで末尾に行くものを、保有にも候補にも入れておく。"""
    return _list_base(
        holdings=(
            _pfe(),
            replace(_vti(), price=None),
            replace(_txn(), dividend_yield=None),
        ),
        candidates=(
            _ko(),
            _msft(target_buy_price=None),
            _jnj(dividend_yield=None),
            _schd(price=None),
        ),
    )


def _list_reached() -> PortfolioSnapshot:
    """想定買値に到達した候補を含む。KO が買値を下回っている。"""
    return _list_base(
        candidates=(
            _ko(price=Decimal("57.30")),  # 想定買値 60.00 を下回った
            _msft(),
            _jnj(),
            _schd(),
        )
    )


def _list_candidates_unreadable() -> PortfolioSnapshot:
    """保有は読めるが候補を読めない。候補節に「読み込めませんでした」が出る。"""
    return _list_base(candidates=(), candidates_readable=False)


def _list_candidates_unreadable_no_holdings() -> PortfolioSnapshot:
    """保有0件かつ候補を読めない。empty にならないことの確認用。"""
    return _list_base(holdings=(), candidates=(), candidates_readable=False)


HOLDINGS_SCENARIOS: dict[str, Callable[[], PortfolioSnapshot]] = {
    "normal": _list_normal,
    "loading": _list_loading,
    "error": _list_error,
    "empty": _list_empty,
    "holdings_only": _list_holdings_only,
    "candidates_only": _list_candidates_only,
    "missing": _list_missing,
    "reached": _list_reached,
    "candidates_unreadable": _list_candidates_unreadable,
    "candidates_unreadable_no_holdings": _list_candidates_unreadable_no_holdings,
}


def get_holdings_scenario(name: str) -> PortfolioSnapshot:
    """未知の名前は KeyError。開発用の切替なので、黙って既定へ落とさない。"""
    return HOLDINGS_SCENARIOS[name]()
