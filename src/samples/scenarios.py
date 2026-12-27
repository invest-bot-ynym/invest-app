"""ダミーデータ。すべて架空の値（docs/design/SAMPLE_DATA.md）。

Phase 1 では DB にもファイルにも触れない。ここのリテラルだけを使う。
実データを混ぜないこと。
"""

from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from typing import TypedDict, Unpack

from src.analysis.concentration import Group
from src.analysis.segments import Segment
from src.analysis.signals import NO_THESIS, SignalKind, kinds_for
from src.domain.signal_board import (
    THESIS_KINDS,
    HoldingSignals,
    OpenEvent,
    ShownSignal,
    ShownState,
    WaitReason,
)
from src.domain.types import (
    Analysis,
    Candidate,
    EntryPriceSource,
    Holding,
    PortfolioSnapshot,
    PreviousValues,
    SecurityKind,
    Settings,
    ThesisNotes,
)
from src.market.candidate_list import CandidateCounts

DEFAULT_SCENARIO = "normal"

# 足が確定しているはずの最新の取引日（金曜）と、その前の取引日
_EXPECTED = date(2026, 7, 24)
_PREVIOUS = date(2026, 7, 23)
_UPDATED_AT = datetime(2026, 7, 27, 7, 10)
# 「今年」「直近12か月」の基準日（SAMPLE_DATA.md「長期保有の配当の実績」の基準日）
_TODAY = date(2026, 7, 27)

# ホームのダミー表示の「条件がそろった候補」の数
SAMPLE_CANDIDATE_COUNTS = CandidateCounts(trade_date=_EXPECTED, rotation=3, multibagger=2)


def _signals(
    segment: Segment,
    *,
    close: str,
    entry_value: str | None,
    high: str | None = None,
    is_etf: bool = False,
    fired: tuple[SignalKind, ...] = (),
    events: tuple[OpenEvent, ...] = (),
    waiting: ShownSignal | None = None,
    trade_date: date = _EXPECTED,
) -> HoldingSignals:
    """架空の判定の結果。`waiting` を渡すと、全部の種別がその状態になる。"""

    def shown(kind: SignalKind) -> ShownSignal:
        if waiting is not None:
            return waiting
        if kind in THESIS_KINDS:
            return ShownSignal(ShownState.UNKNOWN, WaitReason.INPUT, missing=NO_THESIS)
        return ShownSignal(ShownState.FIRED if kind in fired else ShownState.CLEAR)

    return HoldingSignals(
        trade_date=trade_date,
        close=Decimal(close),
        entry_value=None if entry_value is None else Decimal(entry_value),
        high=None if high is None else Decimal(high),
        states={kind: shown(kind) for kind in kinds_for(segment, is_etf=is_etf)},
        open_events=events,
    )


def _event(kind: SignalKind, setting: str, value: int) -> OpenEvent:
    return OpenEvent(
        event_id=1,
        kind=kind,
        occurred_on=_EXPECTED,
        found_on=_EXPECTED,
        stage=1,
        resolved_on=None,
        decision=None,
        decided_on=None,
        settings={setting: value},
        evidence={},
    )


def _pfe() -> Holding:
    return Holding(
        ticker="SMPA",
        name="サンプル製薬",
        segment=Segment.CORE,
        kind=SecurityKind.STOCK,
        category_label="長期保有・高配当個別株",
        entry_date=date(2024, 3, 12),
        entry_price=Decimal("28.50"),
        entry_price_source=EntryPriceSource.FILL,
        signals=_signals(Segment.CORE, close="26.80", entry_value="28.50"),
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
        segment=Segment.CORE,
        kind=SecurityKind.ETF,
        category_label="長期保有・インデックスETF",
        entry_date=date(2023, 11, 2),
        entry_price=Decimal("268.00"),
        entry_price_source=EntryPriceSource.LEGACY_AVERAGE,
        signals=_signals(Segment.CORE, is_etf=True, close="295.40", entry_value="268.00"),
        analysis=Analysis(
            last_analyzed=date(2026, 7, 19),
            thesis="維持",
            caution_level="低い",
            summary="分配金が前回から増えました。経費率は 0.03% のままです。",
            has_previous=True,
        ),
    )


def _txn() -> Holding:
    return Holding(
        ticker="SMPS",
        name="サンプル半導体",
        segment=Segment.ROTATION,
        kind=SecurityKind.STOCK,
        category_label="乗換戦略",
        entry_date=date(2026, 5, 18),
        entry_price=Decimal("182.30"),
        entry_price_source=EntryPriceSource.FILL,
        signals=_signals(
            Segment.ROTATION, close="198.20", entry_value="182.30", high="205.00"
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
    確認できるようにするために足す（設計書 3-4）。
    """
    return Holding(
        ticker="ACME",
        name="アクメ・ロボティクス",
        segment=Segment.MULTIBAGGER,
        kind=SecurityKind.STOCK,
        category_label="育成戦略・成長株",
        entry_date=date(2026, 2, 9),
        entry_price=Decimal("45.00"),
        entry_price_source=EntryPriceSource.FILL,
        signals=_signals(Segment.MULTIBAGGER, close="58.30", entry_value="45.00", high="62.00"),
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
    expected_day: date | None
    error_unavailable_items: tuple[str, ...]
    is_sample: bool
    today: date | None
    same_industry: tuple[Group, ...]


def _base(**kwargs: Unpack[_SnapshotOverrides]) -> PortfolioSnapshot:
    """既定のスナップショットを作り、渡された欄だけ差し替える。

    ⚠ `dict(...)` に集めて `**` で展開しない。値の型がばらつくと
    `dict[str, object]` に推論され、展開のたびに全欄ぶんの型エラーが出る
    （2026-09-08 に9件を実測）。`replace` なら型が保たれる。
    """
    defaults = PortfolioSnapshot(
        holdings=(_pfe(), _vti(), _txn(), _acme()),
        settings=Settings(),
        data_as_of=_EXPECTED,
        updated_at=_UPDATED_AT,
        expected_day=_EXPECTED,
        is_sample=True,
        today=_TODAY,
    )
    return replace(defaults, **kwargs)


# --- 各シナリオ -------------------------------------------------------------


def _txn_stopped() -> Holding:
    """損切りの線を割った SMPS（利益を守る線は割っていない）。"""
    return replace(
        _txn(),
        signals=_signals(
            Segment.ROTATION,
            close="170.00",
            entry_value="182.30",
            high="185.00",
            fired=(SignalKind.STOP,),
            events=(_event(SignalKind.STOP, "rotation_stop_pct", 5),),
        ),
    )


def _jumped() -> Holding:
    """株価が大きく動いて、次の取引日を待っている乗換の銘柄。"""
    return replace(
        _txn(),
        ticker="SMPT",
        name="サンプル電子部品",
        signals=_signals(
            Segment.ROTATION,
            close="96.00",
            entry_value="90.00",
            high="99.00",
            waiting=ShownSignal(ShownState.UNKNOWN, WaitReason.JUMP, day=_EXPECTED),
            trade_date=_PREVIOUS,
        ),
        analysis=None,
    )


def _normal() -> PortfolioSnapshot:
    return _base(holdings=(_pfe(), _vti(), _txn_stopped(), _acme()))


def _sell_and_undecided() -> PortfolioSnapshot:
    return _base(holdings=(_pfe(), _vti(), _txn_stopped(), _jumped(), _acme()))


def _waiting() -> PortfolioSnapshot:
    """全部の銘柄が最新の取引日の株価を取得中（前の判定はある）。"""
    pending = ShownSignal(ShownState.PENDING, WaitReason.FETCHING)
    holdings: list[Holding] = []
    for holding in (_pfe(), _vti(), _txn(), _acme()):
        assert holding.signals is not None
        states = dict.fromkeys(holding.signals.states, pending)
        signals = replace(holding.signals, states=states, trade_date=_PREVIOUS)
        holdings.append(replace(holding, signals=signals))
    return _base(holdings=tuple(holdings))


def _review() -> PortfolioSnapshot:
    """見直しの合図だけ（ACME の急落）。"""
    acme = replace(
        _acme(),
        signals=_signals(
            Segment.MULTIBAGGER,
            close="42.00",
            entry_value="45.00",
            high="62.00",
            fired=(SignalKind.DRAWDOWN,),
            events=(_event(SignalKind.DRAWDOWN, "multibagger_drawdown_pct", 30),),
        ),
    )
    return _base(holdings=(_pfe(), _vti(), _txn(), acme))


def _normal_missing() -> PortfolioSnapshot:
    """SMPS の買った日と買値が未登録。"""
    missing = ShownSignal(ShownState.UNKNOWN, WaitReason.INPUT, missing="買った日")
    smps = replace(
        _txn(),
        entry_date=None,
        entry_price=None,
        entry_price_source=None,
        signals=_signals(Segment.ROTATION, close="198.20", entry_value=None, waiting=missing),
    )
    return _base(holdings=(_pfe(), _vti(), smps))


def _zero() -> PortfolioSnapshot:
    """合図も、判定できていないものも無い。"""
    return _base()


def _error() -> PortfolioSnapshot:
    return _base(
        base_data_readable=False,
        holdings=(),
        previous=PreviousValues(as_of=datetime(2026, 7, 26, 7, 5)),
        error_unavailable_items=(
            "本日の株価",
            "合図の判定",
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


SCENARIOS: dict[str, Callable[[], PortfolioSnapshot]] = {
    "normal": _normal,
    "normal_missing": _normal_missing,
    "sell_and_undecided": _sell_and_undecided,
    "waiting": _waiting,
    "zero": _zero,
    "review": _review,
    "error": _error,
    "error_no_previous": _error_no_previous,
    "empty": _empty,
    "loading": _loading,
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
    planned_segment: Segment
    category_label: str
    price: Decimal | None
    target_buy_price: Decimal | None
    dividend_yield: Decimal | None
    analysis: Analysis | None
    missing_notes: tuple[str, ...]
    thesis_notes: ThesisNotes | None


def _without_close(holding: Holding) -> Holding:
    """株価が無いので、買値からの % を出せない保有。"""
    assert holding.signals is not None
    return replace(holding, signals=replace(holding.signals, close=None))


def _ko(**overrides: Unpack[_CandidateOverrides]) -> Candidate:
    defaults = Candidate(
        ticker="KO",
        name="コカ・コーラ",
        kind=SecurityKind.STOCK,
        planned_segment=Segment.CORE,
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
        planned_segment=Segment.MULTIBAGGER,
        category_label="育成戦略・成長株",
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
        planned_segment=Segment.CORE,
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
        planned_segment=Segment.CORE,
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
        data_as_of=_EXPECTED,
        updated_at=_UPDATED_AT,
        last_import_at=datetime(2026, 7, 27, 6, 30),
        expected_day=_EXPECTED,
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
        error_unavailable_items=("保有銘柄の一覧", "買った日", "買値"),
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
        holdings=(_pfe(), _without_close(_vti()), _txn()),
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
