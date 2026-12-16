"""評価額・損益・年間配当と、その合計。

合計値を黙って出さない（HOME_SCREEN.md 2-7）。内訳が一部欠けている合計は
正しい数字に見えてしまうので、欠けた件数を持ち回して表示側で注記させる。
"""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from src.domain.types import Classification, Holding

_HUNDRED = Decimal("100")


class Completeness(StrEnum):
    """合計値の内訳がどれだけ揃っているか。"""

    COMPLETE = "complete"
    PARTIAL = "partial"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class Aggregate:
    """合計値。amount が None なら金額を一切表示しない。"""

    amount: Decimal | None
    completeness: Completeness
    excluded_count: int


@dataclass(frozen=True)
class HoldingValuation:
    """1銘柄の計算結果。取れなかったものは None のまま持ち回る。"""

    ticker: str
    cost_basis: Decimal | None
    market_value: Decimal | None
    gain: Decimal | None
    gain_ratio: Decimal | None
    annual_dividend: Decimal | None


def _mul(a: Decimal | None, b: Decimal | None) -> Decimal | None:
    return None if a is None or b is None else a * b


def _sub(a: Decimal | None, b: Decimal | None) -> Decimal | None:
    return None if a is None or b is None else a - b


def value_holding(holding: Holding) -> HoldingValuation:
    """1銘柄の評価額・損益・年間配当を出す。"""
    cost_basis = _mul(holding.quantity, holding.average_cost)
    market_value = _mul(holding.quantity, holding.price)
    gain = _sub(market_value, cost_basis)

    # 取得金額が 0 のときは率を出せない（0除算）
    if gain is None or cost_basis is None or cost_basis == 0:
        gain_ratio = None
    else:
        gain_ratio = gain / cost_basis * _HUNDRED

    return HoldingValuation(
        ticker=holding.ticker,
        cost_basis=cost_basis,
        market_value=market_value,
        gain=gain,
        gain_ratio=gain_ratio,
        annual_dividend=_mul(holding.quantity, holding.dividend_per_share_annual),
    )


def aggregate(values: Sequence[Decimal | None]) -> Aggregate:
    """欠損を数えながら合計する。"""
    present = [v for v in values if v is not None]
    excluded = len(values) - len(present)

    if not values:
        return Aggregate(Decimal("0"), Completeness.COMPLETE, 0)
    if not present:
        return Aggregate(None, Completeness.UNAVAILABLE, excluded)

    total = sum(present, Decimal("0"))
    if excluded:
        return Aggregate(total, Completeness.PARTIAL, excluded)
    return Aggregate(total, Completeness.COMPLETE, 0)


@dataclass(frozen=True)
class Composition:
    """コア・サテライト構成（評価額ベース）。"""

    core: Aggregate
    satellite: Aggregate
    core_ratio: Decimal | None
    satellite_ratio: Decimal | None


def composition(holdings: Sequence[Holding]) -> Composition:
    """評価額ベースの構成比。片方でも欠けていれば比率を出さない。

    欠けた内訳を含む比率は「正しい割合」に見えてしまうため。
    """
    core_values = [
        value_holding(h).market_value
        for h in holdings
        if h.classification is Classification.CORE
    ]
    satellite_values = [
        value_holding(h).market_value
        for h in holdings
        if h.classification is Classification.SATELLITE
    ]
    core = aggregate(core_values)
    satellite = aggregate(satellite_values)

    incomplete = Completeness.COMPLETE
    if core.completeness is not incomplete or satellite.completeness is not incomplete:
        return Composition(core, satellite, None, None)

    total = (core.amount or Decimal("0")) + (satellite.amount or Decimal("0"))
    if total == 0:
        return Composition(core, satellite, None, None)

    return Composition(
        core=core,
        satellite=satellite,
        core_ratio=(core.amount or Decimal("0")) / total * _HUNDRED,
        satellite_ratio=(satellite.amount or Decimal("0")) / total * _HUNDRED,
    )


def total_gain_ratio(gain: Aggregate, cost_basis: Aggregate) -> Decimal | None:
    """合計の評価損益率(%)。

    どちらかの金額が無い、または取得金額の合計が 0 のときは出さない
    （0除算になるうえ、率に意味が無い）。

    内訳が一部欠けている場合でも率は出す。暫定であることは金額側に付く
    `! 一部除外` が示すので、率まで隠すと画面から情報が減るだけになる。
    """
    if gain.amount is None or cost_basis.amount is None or cost_basis.amount == 0:
        return None
    return gain.amount / cost_basis.amount * _HUNDRED
